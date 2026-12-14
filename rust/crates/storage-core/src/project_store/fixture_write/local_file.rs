//! Explicit local document import; existing account and original catalog schema.
mod catalog;
mod plan;

use super::session::{regular, FixtureWriteSession};
use crate::Result;
use rusqlite::{params, TransactionBehavior};
use serde_json::Value;
use std::path::Path;

pub fn preview(path: &Path, pattern: &str) -> Result<Value> {
    Ok(plan::read(path, pattern)?.preview())
}

impl FixtureWriteSession {
    /// Caller reviewed this exact file and split plan. A new source and all
    /// its chapters commit together. Never replace an existing binding.
    pub fn import_local_file(
        &mut self,
        scope: (i64, i64),
        path: &Path,
        pattern: &str,
        expected: &str,
    ) -> Result<i64> {
        let (account, project) = scope;
        if account <= 0 || project <= 0 || !self.writes_available() {
            return Err("invalid or blocked local import scope".into());
        }
        let plan = plan::read(path, pattern)?;
        if plan.fingerprint != expected {
            return Err("file or chapter plan changed since preview".into());
        }
        let catalog_path = self.root.join("source_parser/china_projects.db");
        regular(&catalog_path)?;
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let owner: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM projects WHERE id=?1 AND account_id=?2)",
            params![project, account],
            |r| r.get(0),
        )?;
        let existing: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM project_sources WHERE project_id=?1
             AND (source_url=?2 OR (domain='file' AND external_book_id=?3)))",
            params![project, plan.url, plan.external],
            |r| r.get(0),
        )?;
        if !owner || existing {
            return Err("project ownership changed or source already imported".into());
        }
        // Catalog insertion is idempotent and never alters existing rows.
        // As in the original app, the two DBs have separate commits; an
        // admitted catalog record can remain if project insertion fails.
        let book = catalog::ensure(&catalog_path, &plan)?;
        let first: bool = tx.query_row(
            "SELECT NOT EXISTS(SELECT 1 FROM project_sources WHERE project_id=?1)",
            [project],
            |r| r.get(0),
        )?;
        tx.execute(
            "INSERT INTO project_sources(project_id,source_book_id,source_url,domain,
             external_book_id,toc_count,is_primary,auto_check) VALUES(?,?,?,'file',?,?,?,0)",
            params![
                project,
                book,
                plan.url,
                plan.external,
                i64::try_from(plan.chapters.len())?,
                i64::from(first)
            ],
        )?;
        let source = tx.last_insert_rowid();
        for chapter in &plan.chapters {
            tx.execute(
                "INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,
                 chapter_url,source_text,text_len,parse_status,parse_error)
                 VALUES(?,?,?,?,?,?,'saved','')",
                params![
                    source,
                    chapter.index,
                    chapter.title,
                    chapter.url,
                    chapter.text,
                    i64::try_from(chapter.text.chars().count())?
                ],
            )?;
        }
        if first {
            tx.execute(
                "UPDATE projects SET stage='source',status='text_ready',last_error='',
                 updated_at=CURRENT_TIMESTAMP WHERE id=?1 AND account_id=?2",
                params![project, account],
            )?;
        }
        tx.commit()?;
        Ok(source)
    }
}
