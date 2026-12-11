//! Atomic import of explicitly selected completed translations.
mod record;

use self::record::{classify, records, Decision, Record};
use super::base::{changed, clean, one, require_id, ProjectStore};
use crate::Result;
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

pub(super) fn digest(text: &str) -> String {
    format!("{:x}", Sha256::digest(text.as_bytes()))
}

fn current(conn: &Connection, source: i64, index: i64) -> Result<Value> {
    one(
        conn,
        "SELECT translated_text,translated_html,publish_status,translation_status
        FROM source_chapters WHERE project_source_id=? AND chapter_index=?",
        params![source, index],
    )
}

pub(super) fn review(conn: &Connection, source: i64, items: &[Value]) -> Result<Vec<Value>> {
    let rows = records(items)?;
    rows.iter()
        .map(|item| {
            let old = current(conn, source, item.index)?;
            let text = old["translated_text"].as_str().unwrap_or("");
            let html = old["translated_html"].as_str().unwrap_or("");
            Ok(json!({
                "chapter_index":item.index,"exists":!old.is_null(),"old_text":text,
                "expected_translation_hash":digest(text),
                "publish_status":old["publish_status"].as_str().unwrap_or(""),
                "translation_status":old["translation_status"].as_str().unwrap_or(""),
                "has_translation":!clean(text).is_empty()||!clean(html).is_empty(),
                "unchanged":text==item.text,
                "protected":matches!(old["publish_status"].as_str(),Some("published"|"publishing"))
            }))
        })
        .collect()
}

fn write(conn: &Connection, source: i64, item: &Record<'_>, missing: bool) -> Result<()> {
    if missing {
        conn.execute(
            "INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,chapter_url,
            source_text,text_len,parse_status,parse_error) VALUES(?,?,?,'','',0,'toc','')",
            params![source, item.index, item.title],
        )?;
    }
    changed(conn.execute("UPDATE source_chapters SET translated_text=?,translated_html=?,translated_text_len=?,
        chapter_title=CASE WHEN TRIM(chapter_title)='' THEN ? ELSE chapter_title END,
        translation_status='edited',translation_error='',translation_source_hash='',translation_qc_json='{}',
        translation_quality_status='',translation_quality_json='{}',translation_revision_id=0,
        translated_at=CURRENT_TIMESTAMP,translation_edited_at=CURRENT_TIMESTAMP,
        publish_status='',publish_error='',updated_at=CURRENT_TIMESTAMP
        WHERE project_source_id=? AND chapter_index=?",
        params![item.text,item.html,i64::try_from(item.text.chars().count())?,item.title,source,item.index])?,
        "prepared translation update lost")
}

#[derive(Default)]
struct Report {
    indexes: Vec<i64>,
    created: usize,
    conflicts: usize,
    published: usize,
    unchanged: usize,
}

impl Report {
    fn value(self) -> Value {
        json!({"imported":self.indexes.len(),"created_source_rows":self.created,
            "skipped_conflicts":self.conflicts,"skipped_published":self.published,
            "unchanged":self.unchanged,"chapter_indexes":self.indexes})
    }
}

fn apply(conn: &Connection, source: i64, items: &[Record<'_>]) -> Result<Report> {
    let mut report = Report::default();
    for item in items {
        let old = current(conn, source, item.index)?;
        match classify(item, &old)? {
            Decision::Published => report.published += 1,
            Decision::Unchanged => report.unchanged += 1,
            Decision::Skip => report.conflicts += 1,
            Decision::Write => {
                write(conn, source, item, old.is_null())?;
                report.created += usize::from(old.is_null());
                report.indexes.push(item.index);
            }
        }
    }
    Ok(report)
}

pub(super) fn validate(items: &[Value]) -> Result<()> {
    records(items).map(|_| ())
}

/// Caller holds an immediate transaction; used by both existing-source import
/// and synthetic-source registration, so a stale conflict rolls back the batch.
pub(super) fn import(conn: &Connection, source: i64, items: &[Value]) -> Result<Value> {
    require_id(source)?;
    let records = records(items)?;
    if records.is_empty() {
        return Ok(Report::default().value());
    }
    let identity = one(
        conn,
        "SELECT domain,external_book_id FROM project_sources WHERE id=?",
        [source],
    )?;
    if identity.is_null() {
        return Err("unknown prepared translation source".into());
    }
    let report = apply(conn, source, &records)?;
    if identity["domain"] == "file"
        && identity["external_book_id"]
            .as_str()
            .is_some_and(|s| s.starts_with("prepared-translations-project-"))
    {
        conn.execute(
            "UPDATE project_sources SET toc_count=(SELECT COUNT(*) FROM source_chapters
            WHERE project_source_id=?),updated_at=CURRENT_TIMESTAMP WHERE id=?",
            params![source, source],
        )?;
    }
    Ok(report.value())
}

impl ProjectStore {
    pub fn import_prepared_chapter_translations(
        &mut self,
        source: i64,
        items: &[Value],
    ) -> Result<Value> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let report = import(&tx, source, items)?;
        tx.commit()?;
        Ok(report)
    }
}

#[cfg(test)]
mod tests;
