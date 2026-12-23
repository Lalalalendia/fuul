//! Read-only whole-book consistency against current, verified native revisions.
//! Unbound legacy/edited/imported chapters are reported as unverified, never OK.
mod scan;

use super::super::{
    super::base::{clean, one, query},
    card::scoped_project,
};
use crate::{
    open_read_only,
    project_store::glossary_ops,
    quality_store::{AuditSnapshot, QualityStore},
    Result,
};
use fuul_source_core::{chapter_context::sha, database_source::xhtml};
use serde_json::{json, Value};
use std::{fs, path::Path};

const MAX_BYTES: i64 = 64 * 1024 * 1024;
const MAX_CHAPTERS: i64 = 20_000;

fn field<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn current_source(row: &Value) -> &str {
    if !clean(field(row, "edited_at")).is_empty() {
        field(row, "edited_source_text")
    } else if !clean(field(row, "normalized_source_text")).is_empty() {
        field(row, "normalized_source_text")
    } else {
        field(row, "source_text")
    }
}

fn open_quality(db: &Path, project: i64) -> Result<Option<QualityStore>> {
    let Some(folder) = glossary_ops::consistency_quality_folder(db, project)? else {
        return Ok(None);
    };
    let path = folder.join("translation_quality.sqlite");
    for name in [
        "translation_quality.sqlite",
        "translation_quality.sqlite-wal",
        "translation_quality.sqlite-shm",
        "translation_quality.sqlite-journal",
    ] {
        let item = folder.join(name);
        match fs::symlink_metadata(&item) {
            Ok(meta)
                if meta.is_file()
                    && !meta.file_type().is_symlink()
                    && item.canonicalize()? == item => {}
            Ok(_) => return Err("invalid quality audit path".into()),
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
                if item == path {
                    return Ok(None);
                }
            }
            Err(err) => return Err(err.into()),
        }
    }
    Ok(Some(QualityStore::open_audit(&path)?))
}

fn bound(row: &Value, audit: &AuditSnapshot) -> bool {
    let source = current_source(row);
    let chapter = row["chapter_index"].as_i64().unwrap_or(0);
    if chapter <= 0
        || source.trim().is_empty()
        || row["translation_status"] != "translated"
        || !field(row, "translation_edited_at").is_empty()
        || field(row, "translation_source_hash") != sha(source)
        || field(row, "translated_html").is_empty()
    {
        return false;
    }
    let title = field(row, "chapter_title");
    let fallback = format!("Chapter {chapter}");
    let title = if title.is_empty() { &fallback } else { title };
    let revision = audit.row();
    revision["original_path"] == format!("OEBPS/chapters/chapter_{chapter:06}.xhtml")
        && revision["source_content"] == xhtml(title, source)
        && revision["translated_content"] == row["translated_html"]
}

pub fn term_consistency(db: &Path, account: i64, project: i64) -> Result<Value> {
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    scoped_project(&tx, account, project)?;
    let Some((glossary, versioned)) = glossary_ops::consistency_glossary(db, &tx, project)? else {
        tx.commit()?;
        return Ok(json!({
            "account_id":account,"project_id":project,"mode":"term_consistency",
            "cache_written":false,"status":"glossary_conflict","terms":[]
        }));
    };
    let budget = one(
        &tx,
        "SELECT COUNT(*) AS chapters,COALESCE(SUM(
            LENGTH(CAST(COALESCE(sc.source_text,'') AS BLOB))+
            LENGTH(CAST(COALESCE(sc.normalized_source_text,'') AS BLOB))+
            LENGTH(CAST(COALESCE(sc.edited_source_text,'') AS BLOB))+
            LENGTH(CAST(COALESCE(sc.translated_html,'') AS BLOB))+
            LENGTH(CAST(COALESCE(sc.chapter_title,'') AS BLOB))),0) AS bytes
         FROM source_chapters sc JOIN project_sources ps ON ps.id=sc.project_source_id
         WHERE ps.project_id=? AND sc.translated_text_len>0",
        [project],
    )?;
    if budget["chapters"].as_i64().unwrap_or(i64::MAX) > MAX_CHAPTERS
        || budget["bytes"].as_i64().unwrap_or(i64::MAX) > MAX_BYTES
    {
        return Err("consistency exceeds book snapshot limit".into());
    }
    let chapters = query(
        &tx,
        "SELECT ps.id AS source,sc.chapter_index,sc.chapter_title,
                sc.source_text,sc.normalized_source_text,sc.edited_source_text,sc.edited_at,
                sc.translated_html,sc.translation_status,sc.translation_edited_at,
                sc.translation_source_hash,sc.translation_revision_id
         FROM source_chapters sc JOIN project_sources ps ON ps.id=sc.project_source_id
         WHERE ps.project_id=? AND sc.translated_text_len>0
         ORDER BY ps.id,sc.chapter_index",
        [project],
    )?;
    let mut scanner = scan::Scanner::new(&glossary, &versioned)?;
    let quality = open_quality(db, project)?;
    let mut checked = 0;
    for row in &chapters {
        let revision = row["translation_revision_id"].as_i64().unwrap_or(0);
        let Some(quality) = &quality else { continue };
        if revision <= 0 {
            continue;
        }
        // A missing, old, corrupt or inconsistent revision is not evidence.
        let Ok(Some(audit)) = quality.bounded_audit(revision) else {
            continue;
        };
        if !bound(row, &audit) {
            continue;
        }
        scanner.chapter(row, audit.provenance())?;
        checked += 1;
    }
    tx.commit()?;
    let terms = scanner.finish();
    Ok(json!({
        "account_id":account,"project_id":project,"mode":"term_consistency",
        "cache_written":false,"chapters":chapters.len(),"checked":checked,
        "unverified":chapters.len()-checked,"terms":terms
    }))
}
