//! Query-only public catalog review shared with the execution preflight.
use super::queue::{self, QueueApproval};
use fuul_application_core::{
    desktop_job_wire::emit,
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
use std::{
    path::{Path, PathBuf},
    time::SystemTime,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    pub(super) consent: String,
    #[serde(default)]
    pub(super) expected: String,
    #[serde(default)]
    pub(super) indexes: Vec<i64>,
    #[serde(default)]
    pub(super) queue: Option<QueueApproval>,
    #[serde(default)]
    pub(super) browser_driver: Option<PathBuf>,
}

pub(super) fn book(before: &Value) -> Result<Book> {
    let source = &before["source"];
    Book::parse(
        source["domain"].as_str().ok_or("missing domain")?,
        source["source_url"].as_str().ok_or("missing book URL")?,
    )
}

pub(super) fn reviewed(before: &Value, toc: &[Value]) -> Result<Value> {
    let missing = public_source::reviewed_missing(before, toc)?;
    let fingerprint = sha(&json!(["FUUL_PUBLIC_SOURCE_V1", before, toc]).to_string());
    Ok(json!({"fingerprint":fingerprint,"toc":toc,"missing":missing,"source":before["source"]}))
}

fn save_requested(req: &Request) -> Result<bool> {
    let save = req.consent == "SAVE_PUBLIC_SOURCE_CATALOG";
    let valid = if save {
        req.queue.is_none()
            && req.expected.len() == 64
            && req.expected.bytes().all(|b| b.is_ascii_hexdigit())
    } else {
        req.consent == "READ_PUBLIC_SOURCE_CATALOG" && req.expected.is_empty()
    };
    if !valid || !req.indexes.is_empty() {
        return Err("explicit public catalog read required".into());
    }
    Ok(save)
}

fn persist_catalog(
    root: &Path,
    scope: Scope,
    before: &Value,
    toc: &[Value],
    review: &Value,
    expected: &str,
) -> Result<()> {
    if review["fingerprint"] != expected {
        return Err("TOC changed after review".into());
    }
    let now = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(root, &now)?;
    let result = writer
        .workspace_publication_store()?
        .save_public_toc(scope, before, toc)?;
    drop(writer);
    emit(&json!({"status":"TOC_SAVED","source":scope.source,"result":result}))
}

pub(super) fn run(root: &Path, scope: Scope, req: Request) -> Result<()> {
    let save = save_requested(&req)?;
    let authorized = req
        .queue
        .as_ref()
        .map(|approval| queue::read(root, scope, approval))
        .transpose()?;
    let before = public_source::read_snapshot(root, scope)?;
    let book = book(&before)?;
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    if req.queue.is_some() && book.requires_manual_collection() {
        return Err("source requires manual collection".into());
    }
    let mut reader = Reader::with_driver(book, req.browser_driver.clone())?;
    let toc = runtime.block_on(reader.toc())?;
    let mut review = reviewed(&before, &toc)?;
    if save {
        return persist_catalog(root, scope, &before, &toc, &review, &req.expected);
    }
    if let (Some(approval), Some(indexes)) = (&req.queue, authorized) {
        queue::restrict(&mut review, &indexes, approval)?;
    }
    emit(&review)
}
