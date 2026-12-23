//! Single saved public chapter preview. Never writes source or translation.
use super::review;
use fuul_application_core::{desktop_job_wire::emit, public_source_collection::Reader};
use fuul_source_core::reader_page::clean_for_domain;
use fuul_storage_core::{
    project_store::{
        desktop_read::chapter_view,
        workspace_exchange::{public_source, Scope},
    },
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    consent: String,
    chapter: i64,
    revision: String,
}

fn entry(before: &Value, snapshot: &Value, req: &Request) -> Result<Value> {
    let row = &snapshot["chapter"];
    if req.consent != "READ_SAVED_PUBLIC_CHAPTER"
        || req.chapter <= 0
        || req.revision.len() != 64
        || snapshot["revision"] != req.revision
        || row["chapter_index"] != req.chapter
        || row["parse_status"] != "saved"
        || row["source_text"]
            .as_str()
            .is_none_or(|s| s.trim().is_empty())
    {
        return Err("saved chapter revision and explicit read required".into());
    }
    let url = row["chapter_url"]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or("missing saved chapter URL")?;
    let title = row["chapter_title"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or("missing saved chapter title")?;
    let rows = before["existing"]
        .as_array()
        .ok_or("missing local catalog")?;
    let mut matches = rows.iter().filter(|item| item["chapter_url"] == url);
    if !matches
        .next()
        .is_some_and(|item| item["chapter_index"] == req.chapter)
        || matches.next().is_some()
    {
        return Err("ambiguous saved chapter URL/index".into());
    }
    Ok(json!({"index":req.chapter,"url":url,"title":title}))
}

fn working(row: &Value) -> &str {
    let edited = row["edited_at"].as_str().unwrap_or("");
    let normalized = row["normalized_source_text"].as_str().unwrap_or("");
    if !edited.trim().is_empty() {
        row["edited_source_text"].as_str().unwrap_or("")
    } else if !normalized.trim().is_empty() {
        normalized
    } else {
        row["source_text"].as_str().unwrap_or("")
    }
}

fn candidate(domain: &str, text: &str) -> Result<String> {
    let text = clean_for_domain(domain, text);
    if text.trim().is_empty() || text.len() > 200_000 {
        return Err("chapter outside manual source-copy size limit".into());
    }
    Ok(text)
}

pub(super) fn run(root: &Path, scope: Scope, req: Request) -> Result<()> {
    let db = root.join("projects.sqlite3");
    let read = || {
        chapter_view::source_snapshot(&db, scope.account, scope.project, scope.source, req.chapter)
    };
    let before = public_source::read_snapshot(root, scope)?;
    let snapshot = read()?;
    let entry = entry(&before, &snapshot, &req)?;
    let book = review::book(&before)?;
    // First slice uses ordinary HTTPS only. Do not start a browser from
    // this cancellable editor operation or silently fall back.
    if book.is_dynamic() {
        return Err("browser-required recollection is not enabled".into());
    }
    book.check_chapter(entry["url"].as_str().ok_or("missing URL")?)?;
    let mut reader = Reader::new(book)?;
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    let page = runtime.block_on(reader.chapter(&entry))?;
    let domain = before["source"]["domain"]
        .as_str()
        .ok_or("missing domain")?;
    let text = candidate(domain, &page.text)?;
    if read()?["revision"] != req.revision || public_source::read_snapshot(root, scope)? != before {
        return Err("source changed during recollection".into());
    }
    let status = if text == working(&snapshot["chapter"]) {
        "UNCHANGED"
    } else {
        "CANDIDATE"
    };
    emit(&json!({
        "status":status,"scope":scope,"chapter":req.chapter,"revision":req.revision,
        "url":entry["url"],"title":page.title,"text":text,"warning":page.warning,
        "cache_written":false
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn request() -> Request {
        Request {
            consent: "READ_SAVED_PUBLIC_CHAPTER".into(),
            chapter: 4,
            revision: "a".repeat(64),
        }
    }

    #[test]
    fn exact_saved_identity_required_before_any_network() {
        let req = request();
        let snapshot = json!({"revision":req.revision,"chapter":{
            "chapter_index":4,"parse_status":"saved","source_text":"原文",
            "chapter_url":"https://101kks.com/txt/123/9.html","chapter_title":"第四章"
        }});
        let before = json!({"existing":[{"chapter_index":4,
            "chapter_url":"https://101kks.com/txt/123/9.html"}]});
        assert_eq!(entry(&before, &snapshot, &req).unwrap()["index"], 4);
        let mut stale = snapshot.clone();
        stale["revision"] = json!("b".repeat(64));
        assert!(entry(&before, &stale, &req).is_err());
        let mut ambiguous = before.clone();
        ambiguous["existing"]
            .as_array_mut()
            .unwrap()
            .push(json!({"chapter_index":5,"chapter_url":"https://101kks.com/txt/123/9.html"}));
        assert!(entry(&ambiguous, &snapshot, &req).is_err());
        let mut empty = snapshot;
        empty["chapter"]["parse_status"] = json!("fuul_toc");
        assert!(entry(&before, &empty, &req).is_err());
    }

    #[test]
    fn preserves_manual_copy_authority_and_bounds_candidate() {
        let row = json!({"source_text":"原文","normalized_source_text":"标准",
            "edited_at":"date","edited_source_text":"手动"});
        assert_eq!(working(&row), "手动");
        assert!(candidate("101kks.com", "").is_err());
        assert!(candidate("101kks.com", &"文".repeat(70_000)).is_err());
    }
}
