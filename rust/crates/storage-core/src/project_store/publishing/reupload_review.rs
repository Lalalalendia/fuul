//! Re-read the same approved cached body and positional file mapping before a replacement.
use super::reupload::{ReuploadItem, ReuploadPlan, ReuploadSelection};
use crate::{open_read_only, project_store::ProjectStore, Result};
use fuul_source_core::{
    book_text::convert_document,
    chapter_context::sha,
    publish_text::reupload::pairs,
    ready_translation::{load_ready_files, reviewed_book_candidates},
    txt_structure::scan,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    fs,
    path::{Path, PathBuf},
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReuploadRequest {
    pub ids: Vec<i64>,
    pub file: Option<PathBuf>,
    pub delay_seconds: f64,
}

fn file_rows(path: &Path) -> Result<Vec<Value>> {
    let meta = fs::symlink_metadata(path)?;
    if !path.is_absolute()
        || !meta.is_file()
        || meta.file_type().is_symlink()
        || !(1..=64 * 1024 * 1024).contains(&meta.len())
    {
        return Err("invalid or oversized replacement file".into());
    }
    match path
        .extension()
        .and_then(|v| v.to_str())
        .map(str::to_ascii_lowercase)
        .as_deref()
    {
        Some("epub") => load_ready_files(&[path.to_owned()]),
        Some("txt" | "docx") => {
            let text = convert_document(path)?.text;
            let boundaries = scan(&text, Some(r"^(?:глава|chapter)\s*№?\s*\d+(?:\b|[.:-])"))?;
            if boundaries.is_empty() {
                load_ready_files(&[path.to_owned()])
            } else {
                reviewed_book_candidates(&text, boundaries, &path.to_string_lossy(), false)
            }
        }
        _ => Err("choose TXT, DOCX or EPUB".into()),
    }
}

fn selections(
    store: &ProjectStore,
    project: i64,
    request: &ReuploadRequest,
) -> Result<Vec<ReuploadSelection>> {
    let ids = request.ids.iter().copied().collect::<BTreeSet<_>>();
    if ids.len() != request.ids.len()
        || ids.is_empty()
        || ids.len() > 32
        || ids.contains(&0)
        || ids.iter().any(|id| *id < 0)
    {
        return Err("select 1 to 32 distinct existing chapter IDs".into());
    }
    let targets = store
        .published_toc(project)?
        .into_iter()
        .filter(|row| {
            row["rulate_chapter_id"]
                .as_i64()
                .is_some_and(|id| ids.contains(&id))
        })
        .collect::<Vec<_>>();
    if targets.len() != ids.len() {
        return Err("selected chapter is not in this book".into());
    }
    if let Some(path) = &request.file {
        let rows = file_rows(path)?;
        if rows.len() != targets.len() {
            return Err("file chapter count must match selected existing chapters".into());
        }
        return pairs(&targets, &rows, &Value::Null)?
            .into_iter()
            .map(|row| {
                Ok(ReuploadSelection::File {
                    remote_id: row["rulate_chapter_id"].as_i64().ok_or("missing ID")?,
                    title: row["new_title"].as_str().ok_or("missing title")?.to_owned(),
                    html: row["chapter_html"]
                        .as_str()
                        .ok_or("missing body")?
                        .to_owned(),
                })
            })
            .collect();
    }
    Ok(targets
        .iter()
        .map(|row| ReuploadSelection::Linked {
            remote_id: row["rulate_chapter_id"].as_i64().unwrap_or(0),
        })
        .collect())
}

impl ProjectStore {
    pub fn review_reupload(
        &self,
        project: i64,
        account: i64,
        request: &ReuploadRequest,
    ) -> Result<(ReuploadPlan, Value)> {
        if !request.delay_seconds.is_finite() || !(0.0..=3600.0).contains(&request.delay_seconds) {
            return Err("invalid replacement delay".into());
        }
        self.sync_scope(project, account)?;
        let plan = self.plan_reupload(project, account, &selections(self, project, request)?)?;
        let mut bytes = 0usize;
        let mut rows = Vec::new();
        for item in plan.items() {
            bytes = bytes
                .checked_add(item.html().len())
                .ok_or("replacement size overflow")?;
            if item.html().len() > 2 * 1024 * 1024 || bytes > 32 * 1024 * 1024 {
                return Err("replacement body exceeds review budget".into());
            }
            rows.push(
                json!({"id":item.id(),"old_title":item.old_title(),"new_title":item.title(),
                "old_body_available":item.old_body_available(),"paid":item.remote()["is_paid"],
                "delayed":item.remote()["is_delayed"],"scheduled_at":item.remote()["scheduled_at"],
                "new_chars":item.html().chars().count(),"revision":item.intent()}),
            );
        }
        let target = plan.target();
        let fingerprint = sha(&json!([
            "FUUL_REUPLOAD_V1",
            target.account,
            target.project,
            target.site_user,
            target.book,
            request.delay_seconds,
            rows
        ])
        .to_string());
        let ready = plan.items().iter().all(ReuploadItem::old_body_available);
        let review = json!({"fingerprint":fingerprint,"ready":ready,"account":account,
            "project":project,"book":target.book,"site_user":target.site_user,
            "delay_seconds":request.delay_seconds,"items":rows});
        Ok((plan, review))
    }
}

pub fn preview_reupload(
    db: &Path,
    project: i64,
    account: i64,
    request: &ReuploadRequest,
) -> Result<Value> {
    let store = ProjectStore {
        conn: open_read_only(db)?,
    };
    let tx = store.conn.unchecked_transaction()?;
    let (_, review) = store.review_reupload(project, account, request)?;
    tx.commit()?;
    Ok(review)
}
