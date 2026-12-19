//! Remote catalog observation; no write authority.
use fuul_application_core::{
    desktop_job_wire::emit,
    public_source_collection::{Book, Reader},
};
use fuul_source_core::{reader_page::TocEntry, source_monitor as policy};
use fuul_storage_core::{project_store::workspace_exchange::Scope, Result};
use serde_json::{json, Value};

pub(super) struct Observation {
    pub(super) remote: Vec<Value>,
    plan: policy::AppendPlan,
}

fn entries(rows: &[Value]) -> Result<Vec<TocEntry>> {
    rows.iter()
        .map(|row| {
            Ok(TocEntry {
                title: row["title"].as_str().ok_or("missing title")?.into(),
                url: row["url"].as_str().ok_or("missing chapter URL")?.into(),
            })
        })
        .collect()
}

pub(super) fn observe(book: Book, before: &Value) -> Result<Observation> {
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    let mut reader = Reader::new(book)?;
    let remote = runtime.block_on(reader.toc())?;
    let old = before["toc"].as_array().ok_or("missing monitor TOC")?;
    let plan = policy::plan_append(&entries(old)?, &entries(&remote)?, old.len())?;
    Ok(Observation { remote, plan })
}

pub(super) fn preview(
    scope: Scope,
    expected: &str,
    now: i64,
    hours: i64,
    observation: Observation,
) -> Result<()> {
    let plan = observation.plan;
    let appended: Vec<_> = plan
        .appended
        .iter()
        .map(|row| json!({"title":row.title,"url":row.url}))
        .collect();
    emit(&json!({
        "status":"PROBED","fingerprint":expected,"toc_count":plan.count,
        "toc_hash":plan.digest,"appended":appended,"persisted":false,
        "next_check_at":policy::success_next_check_at(scope.source,hours,now)
    }))
}

pub(super) fn book(before: &Value) -> Result<Book> {
    let source = &before["source"];
    let book = Book::parse(
        source["domain"].as_str().ok_or("missing domain")?,
        source["source_url"].as_str().ok_or("missing source URL")?,
    )?;
    if book.requires_manual_collection() {
        return Err("catalogue requires manual review".into());
    }
    Ok(book)
}
