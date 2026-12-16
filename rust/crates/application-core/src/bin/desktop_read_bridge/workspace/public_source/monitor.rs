//! Explicit read-only monitor probe. No background scheduling or TOC writes.
use crate::workspace::rulate_job::request;
use fuul_application_core::{
    desktop_job_wire::{acknowledge, emit},
    public_source_collection::{Book, Reader},
};
use fuul_source_core::{reader_page::TocEntry, source_monitor as policy};
use fuul_storage_core::{
    project_store::{source_monitor, workspace_exchange::Scope},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    consent: String,
    now: i64,
    interval_hours: i64,
    #[serde(default)]
    expected: String,
}

fn entries(rows: &Value) -> Result<Vec<TocEntry>> {
    rows.as_array()
        .ok_or("missing monitor TOC")?
        .iter()
        .map(|row| {
            Ok(TocEntry {
                title: row["title"].as_str().ok_or("missing title")?.into(),
                url: row["url"].as_str().ok_or("missing chapter URL")?.into(),
            })
        })
        .collect()
}

fn probe(root: &Path, scope: Scope, req: &Request, before: &Value, now: &str) -> Result<()> {
    let source = &before["source"];
    let book = Book::parse(
        source["domain"].as_str().ok_or("missing domain")?,
        source["source_url"].as_str().ok_or("missing source URL")?,
    )?;
    if !acknowledge("source_monitor_probe", 0, 1)? {
        return emit(&json!({"status":"CANCELLED","remote_requests":0,"persisted":false}));
    }
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    let mut reader = Reader::new(book)?;
    let remote = runtime.block_on(reader.toc())?;
    if source_monitor::review(root, scope, now)? != *before {
        return Err("local monitor binding changed during probe".into());
    }
    let old = entries(&before["toc"])?;
    let plan = policy::plan_append(&old, &entries(&json!(remote))?, old.len())?;
    let appended: Vec<_> = plan
        .appended
        .iter()
        .map(|row| json!({"title":row.title,"url":row.url}))
        .collect();
    emit(&json!({
        "status":"PROBED","fingerprint":req.expected,"toc_count":plan.count,
        "toc_hash":plan.digest,"appended":appended,"persisted":false,
        "next_check_at":policy::success_next_check_at(scope.source,req.interval_hours,req.now)
    }))
}

pub(super) fn run(root: &Path, scope: Scope) -> Result<()> {
    let req: Request = request()?;
    let now = policy::utc_iso(req.now).ok_or("invalid monitor time")?;
    if !matches!(req.interval_hours, 1 | 3 | 6 | 12 | 24) {
        return Err("invalid monitor interval".into());
    }
    let before = source_monitor::review(root, scope, &now)?;
    match req.consent.as_str() {
        "REVIEW_LOCAL_SOURCE_MONITOR" if req.expected.is_empty() => emit(&before),
        "PROBE_APPROVED_SOURCE_MONITOR" if before["fingerprint"] == req.expected => {
            probe(root, scope, &req, &before, &now)
        }
        _ => Err("explicit fresh source monitor approval required".into()),
    }
}
