//! Query-only public catalog review shared with the execution preflight.
use fuul_application_core::{
    desktop_job_wire::emit,
    public_source_collection::{Book, Reader},
};
use fuul_source_core::chapter_context::sha;
use fuul_storage_core::{
    project_store::workspace_exchange::{public_source, Scope},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    pub(super) consent: String,
    #[serde(default)]
    pub(super) expected: String,
    #[serde(default)]
    pub(super) indexes: Vec<i64>,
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

pub(super) fn run(root: &Path, scope: Scope, req: Request) -> Result<()> {
    if req.consent != "READ_PUBLIC_SOURCE_CATALOG"
        || !req.expected.is_empty()
        || !req.indexes.is_empty()
    {
        return Err("explicit public catalog read required".into());
    }
    let before = public_source::read_snapshot(root, scope)?;
    let book = book(&before)?;
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    let mut reader = Reader::new(book)?;
    let toc = runtime.block_on(reader.toc())?;
    emit(&reviewed(&before, &toc)?)
}
