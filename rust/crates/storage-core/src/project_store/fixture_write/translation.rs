//! Scoped database-to-translator boundary; only an admitted fixture owner.
use super::{quality, session::FixtureWriteSession};
use crate::{
    project_store::{
        base::clean,
        chapter_ops::{write_prepared_in, PreparedTranslation},
        desktop_read::chapter_view,
    },
    quality_store::AuditSnapshot,
    Result,
};
use fuul_source_core::chapter_context::sha;
use rusqlite::{Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
};

#[derive(Clone, Copy)]
pub struct ChapterIdentity {
    pub account: i64,
    pub project: i64,
    pub source: i64,
    pub chapter: i64,
}

pub struct TranslationSource {
    identity: ChapterIdentity,
    title: String,
    text: String,
    hash: String,
    source_revision: String,
    target_revision: String,
    root: PathBuf,
}

impl TranslationSource {
    pub fn identity(&self) -> ChapterIdentity {
        self.identity
    }

    pub fn title(&self) -> &str {
        &self.title
    }

    pub fn text(&self) -> &str {
        &self.text
    }

    pub fn source_hash(&self) -> &str {
        &self.hash
    }

    pub fn revisions(&self) -> [&str; 2] {
        [&self.source_revision, &self.target_revision]
    }
}

fn field<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn working_text(row: &Value) -> &str {
    if !clean(field(row, "edited_at")).is_empty() {
        field(row, "edited_source_text")
    } else if !clean(field(row, "normalized_source_text")).is_empty() {
        field(row, "normalized_source_text")
    } else {
        field(row, "source_text")
    }
}

fn blank_target(row: &Value) -> Result<()> {
    for name in [
        "translation_edited_at",
        "translated_html",
        "translated_text",
        "published_at",
        "publish_status",
    ] {
        if !field(row, name).is_empty() {
            return Err("existing, edited or published translation is protected".into());
        }
    }
    if row["translated_text_len"].as_i64() != Some(0) {
        return Err("nonempty translation is protected".into());
    }
    Ok(())
}

fn source_and_target(conn: &Connection, key: ChapterIdentity) -> Result<(Value, Value)> {
    let source = chapter_view::source_row(conn, key.account, key.project, key.source, key.chapter)?;
    let target =
        chapter_view::translation_row(conn, key.account, key.project, key.source, key.chapter)?;
    blank_target(&target)?;
    Ok((source, target))
}

fn prepare_source(
    conn: &Connection,
    root: &Path,
    key: ChapterIdentity,
) -> Result<TranslationSource> {
    let (source, target) = source_and_target(conn, key)?;
    if target["translation_status"] == "translating" {
        return Err("target already belongs to an active translation".into());
    }
    let text = working_text(&source);
    if clean(text).is_empty() || text.len() > 200_000 {
        return Err("empty or oversized source text".into());
    }
    let title = field(&source, "chapter_title");
    Ok(TranslationSource {
        identity: key,
        title: if title.is_empty() {
            format!("Chapter {}", key.chapter)
        } else {
            title.to_owned()
        },
        text: text.to_owned(),
        hash: sha(text),
        source_revision: chapter_view::revision(&source)?,
        target_revision: chapter_view::revision(&target)?,
        root: root.to_path_buf(),
    })
}

impl TranslationSource {
    /// Read-only preparation with the same source and blank-target contract.
    /// No workspace, backup or write session is created.
    pub fn review(root: &Path, key: ChapterIdentity) -> Result<Self> {
        let conn = crate::open_read_only(&root.join("projects.sqlite3"))?;
        let tx = conn.unchecked_transaction()?;
        let prepared = prepare_source(&tx, root, key)?;
        tx.commit()?;
        Ok(prepared)
    }
}

impl FixtureWriteSession {
    /// Keep a full source/target revision and exact Python working-text authority.
    pub fn translation_source(&self, key: ChapterIdentity) -> Result<TranslationSource> {
        let tx = self.store.conn.unchecked_transaction()?;
        let prepared = prepare_source(&tx, &self.root, key)?;
        tx.commit()?;
        Ok(prepared)
    }

    pub fn create_translation_workspace(&self, job: &str) -> Result<PathBuf> {
        if job.is_empty()
            || job.len() > 64
            || !job
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        {
            return Err("invalid translation job identity".into());
        }
        let path = self.root.join(format!(".fuul-translation-{job}"));
        fs::create_dir(&path)?;
        if path.canonicalize()? != path {
            return Err("redirected translation workspace".into());
        }
        Ok(path)
    }

    /// The caller imports a locally validated deterministic result. No
    /// overwrite of an existing target, manual edit or changed source.
    pub fn commit_translation(
        &mut self,
        source: &TranslationSource,
        item: &PreparedTranslation,
        accepted: &AuditSnapshot,
    ) -> Result<i64> {
        let key = source.identity;
        if source.root != self.root
            || item.chapter_index != key.chapter
            || item.source_hash != source.hash
            || item.status != "translated"
            || item.quality_status != "deterministic_accepted"
            || item.revision_id <= 0
            || clean(&item.text).is_empty()
            || item.html.len() > 1_000_000
        {
            return Err("invalid scoped translation result".into());
        }
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let (current, target) = source_and_target(&tx, key)?;
        if chapter_view::revision(&current)? != source.source_revision
            || chapter_view::revision(&target)? != source.target_revision
            || sha(working_text(&current)) != source.hash
        {
            return Err("source or target changed after translation preparation".into());
        }
        // Quality IDs are local to the original project-wide quality DB,
        // never the temporary job's independently numbered database.
        let mut item = item.clone();
        let revision = quality::register(&source.root, key.project, &item, accepted)?;
        item.revision_id = revision;
        item.quality["revision_id"] = serde_json::json!(revision);
        if write_prepared_in(&tx, key.source, key.chapter, &item)? != 1 {
            return Err("translation commit lost target ownership".into());
        }
        tx.commit()?;
        Ok(revision)
    }
}

fn web_item(source: &TranslationSource, model: &str, body: &str) -> Result<PreparedTranslation> {
    let text = body.trim();
    if text.is_empty() || text.len() > 500_000 || model.trim().is_empty() || model.len() > 128 {
        return Err("invalid AI Studio translation or model".into());
    }
    let html = text
        .replace("\r\n", "\n")
        .replace('\r', "\n")
        .split("\n\n")
        .map(str::trim)
        .filter(|part| !part.is_empty())
        .map(|part| {
            format!(
                "<p>{}</p>",
                part.replace('&', "&amp;")
                    .replace('<', "&lt;")
                    .replace('>', "&gt;")
                    .replace('\n', "<br />\n")
            )
        })
        .collect::<Vec<_>>()
        .join("\n");
    if html.len() > 1_000_000 {
        return Err("oversized AI Studio translation HTML".into());
    }
    Ok(PreparedTranslation {
        chapter_index: source.identity.chapter,
        html,
        text: text.to_owned(),
        status: "translated".into(),
        error: String::new(),
        source_hash: source.hash.clone(),
        quality_status: String::new(),
        quality: json!({"source":"ai_studio_web","model":model,"review_required":true}),
        revision_id: 0,
    })
}

fn commit_web_in(
    conn: &mut Connection,
    source: &TranslationSource,
    item: &PreparedTranslation,
) -> Result<()> {
    let key = source.identity;
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let (current, target) = source_and_target(&tx, key)?;
    if target["translation_status"] == "translating"
        || chapter_view::revision(&current)? != source.source_revision
        || chapter_view::revision(&target)? != source.target_revision
        || sha(working_text(&current)) != source.hash
    {
        return Err("source, target or translation ownership changed".into());
    }
    if write_prepared_in(&tx, key.source, key.chapter, item)? != 1 {
        return Err("AI Studio translation lost target ownership".into());
    }
    tx.commit()?;
    Ok(())
}

impl FixtureWriteSession {
    /// Save a browser-completed plain-text response as a legacy, unreviewed translation.
    /// No deterministic quality receipt or manual-edit authority is synthesized.
    pub fn commit_web_translation(
        &mut self,
        source: &TranslationSource,
        model: &str,
        body: &str,
    ) -> Result<()> {
        if source.root != self.root || !self.writes_available() {
            return Err("AI Studio writer unavailable or workspace changed".into());
        }
        let item = web_item(source, model, body)?;
        commit_web_in(&mut self.store.conn, source, &item)
    }
}

#[cfg(test)]
#[path = "translation/web_tests.rs"]
mod web_tests;
