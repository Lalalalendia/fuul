//! Review public catalog, explicitly admit selected missing indices, append only.
#[path = "public_source/execution.rs"]
mod execution;
use super::{paths::check, rulate_job::{identity, request}};
use fuul_application_core::{
    desktop_job_wire::{acknowledge, emit},
    public_source_collection::{Book, Reader},
};
use fuul_source_core::chapter_context::sha;
use fuul_storage_core::{
    project_store::{
        fixture_write::FixtureWriteSession,
        workspace_exchange::{public_source, Scope},
    },
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{ffi::OsStr, path::Path, time::SystemTime};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    consent: String,
    #[serde(default)]
    expected: String,
    #[serde(default)]
    indexes: Vec<i64>,
}

fn book(before: &Value) -> Result<Book> {
    let source = &before["source"];
    Book::parse(
        source["domain"].as_str().ok_or("missing domain")?,
        source["source_url"].as_str().ok_or("missing book URL")?,
    )
}

fn reviewed(before: &Value, toc: &[Value]) -> Result<Value> {
    let missing = public_source::reviewed_missing(before, toc)?;
    let fingerprint = sha(&json!(["FUUL_PUBLIC_SOURCE_V1",before,toc]).to_string());
    Ok(json!({"fingerprint":fingerprint,"toc":toc,"missing":missing,"source":before["source"]}))
}

fn terminal(scope: Scope, status: &str, total: usize, result: Value) -> Result<()> {
    emit(&json!({"event":"source_finished","status":status,"source":scope.source,
        "total":total,"result":result,"worker_closed":true}))
}

fn collect(root: &Path, scope: Scope, req: Request) -> Result<()> {
    execution::validate(&req)?;
    let now = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(root, &now)?;
    let store = writer.workspace_publication_store()?;
    let before = store.public_source_snapshot(scope)?;
    let book = book(&before)?;
    let total = req.indexes.len();
    if !acknowledge("source_collection", 0, total)? {
        return terminal(scope, "CANCELLED", total, Value::Null);
    }
    let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build()?;
    let (toc, captured, stopped, failure) = runtime.block_on(execution::capture(book, &before, &req))?;
    if stopped || captured.is_empty() {
        return terminal(scope, if stopped { "CANCELLED" } else { "REVIEW_REQUIRED" }, total,
            json!({"inserted":[],"attempted":captured.len(),"error":failure}));
    }
    if !acknowledge("source_commit", captured.len(), total)? {
        return terminal(scope, "CANCELLED", total, json!({"inserted":[]}));
    }
    let result = store.append_public_source(scope, &before, &toc, &captured)?;
    drop(writer);
    terminal(scope, if failure.is_empty() { "FINISHED" } else { "REVIEW_REQUIRED" }, total,
        json!({"inserted":result["inserted"],"toc_count":result["toc_count"],"error":failure}))
}

pub(super) fn run(mode: &str, root: &Path, owner: &OsStr, project: &OsStr, source: &OsStr) -> Result<()> {
    check(root)?;
    let root = root.canonicalize()?;
    let scope = Scope { account:identity(owner)?, project:identity(project)?, source:identity(source)? };
    let req: Request = request()?;
    if mode == "--workspace-source-review" {
        if req.consent != "READ_PUBLIC_SOURCE_CATALOG" || !req.expected.is_empty() || !req.indexes.is_empty() {
            return Err("explicit public catalog read required".into());
        }
        let before = public_source::read_snapshot(&root, scope)?;
        let book = book(&before)?;
        let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build()?;
        let mut reader = Reader::new(book)?;
        let toc = runtime.block_on(reader.toc())?;
        return emit(&reviewed(&before, &toc)?);
    }
    collect(&root, scope, req)
}
