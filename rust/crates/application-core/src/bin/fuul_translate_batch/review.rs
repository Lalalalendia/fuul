//! Explicit query-only native batch preview. Never opens a write session.
use fuul_application_core::desktop_key_review::{plan_batch, snapshot_disposable, BatchRequest};
use fuul_storage_core::{project_store::desktop_read::chapter_view, Result};
use serde_json::Value;
use std::{
    io::{self, Read},
    path::Path,
};

#[path = "review/draft.rs"]
mod draft_review;
#[path = "review/glossary.rs"]
mod glossary_review;
pub(super) use glossary_review::run as glossary;

fn request<T: serde::de::DeserializeOwned>() -> Result<T> {
    let mut bytes = Vec::new();
    io::stdin().lock().take(65537).read_to_end(&mut bytes)?;
    if bytes.len() > 65536 {
        return Err("oversized batch key review request".into());
    }
    serde_json::from_slice(&bytes).map_err(|_| "invalid batch key review request".into())
}

fn check_chapters(root: &Path, scope: [i64; 3], chapters: &[i64]) -> Result<()> {
    let [account, project, source] = scope;
    let db = root.join("projects.sqlite3");
    for &chapter in chapters {
        chapter_view::source_snapshot(&db, account, project, source, chapter)?;
        let current = chapter_view::translation_snapshot(&db, account, project, source, chapter)?;
        let row = &current["chapter"];
        if row["translated_text_len"].as_i64() != Some(0)
            || [
                "translated_html",
                "translated_text",
                "translation_edited_at",
                "published_at",
                "publish_status",
            ]
            .iter()
            .any(|name| row[*name].as_str() != Some(""))
        {
            return Err("existing, edited or published batch chapter is protected".into());
        }
    }
    Ok(())
}

pub(super) fn plan(root: &Path, scope: [i64; 3]) -> Result<Value> {
    let request: BatchRequest = request()?;
    let review = snapshot_disposable(root)?;
    let plan = plan_batch(&request, &review)?;
    check_chapters(root, scope, &request.chapters)?;
    Ok(plan)
}

/// Secret-free key snapshot scoped to eligible selected chapters. Query only.
pub(super) fn snapshot(root: &Path, scope: [i64; 3]) -> Result<Value> {
    let chapters: Vec<i64> = request()?;
    if !(1..=32).contains(&chapters.len())
        || chapters[0] <= 0
        || chapters.windows(2).any(|pair| pair[0] >= pair[1])
    {
        return Err("invalid key snapshot chapter selection".into());
    }
    let review = snapshot_disposable(root)?;
    check_chapters(root, scope, &chapters)?;
    Ok(review)
}

/// Build an inert draft from a fresh read-only review, not a provider permit.
pub(super) fn draft_receipt(root: &Path, scope: [i64; 3]) -> Result<Value> {
    draft_review::build(root, scope, request()?)
}
