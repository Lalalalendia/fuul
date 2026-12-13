//! Explicit promotion of a terminal, project-bound glossary session.
mod card_view;
mod files;
mod manual;
mod mirror;

pub(super) fn card_snapshot(db: &Path, project: i64, mirror: &[Value]) -> Value {
    card_view::snapshot(db, project, mirror)
}

pub(super) fn manual_pending(root: &Path) -> Result<bool> {
    card_view::pending(root)
}

pub(super) fn recover_manual(conn: &mut Connection, root: &Path) -> Result<()> {
    manual::recover(conn, root)
}

pub(super) fn save_manual(
    conn: &mut Connection,
    root: &Path,
    account: i64,
    project: i64,
    expected: &str,
    changes: &[Value],
) -> Result<()> {
    manual::save_manual(conn, root, account, project, expected, changes)
}

use super::base::{query, ProjectStore};
use crate::{queue::glossary::GlossaryExport, Result};
use fuul_source_core::chapter_context::sha;
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    path::{Path, PathBuf},
};

/// Caller owns the offline profile and identifies the existing project/source.
pub struct GlossaryProject {
    pub database: PathBuf,
    pub project_id: i64,
    pub source_id: i64,
}

impl GlossaryProject {
    pub fn scope(&self, folder: &Path, mode: &str) -> Result<String> {
        if !matches!(mode, "supplement" | "update" | "accumulate") {
            return Err("invalid glossary merge mode".into());
        }
        Ok(sha(&json!([
            folder.canonicalize()?,
            self.database.canonicalize()?,
            self.project_id,
            self.source_id,
            mode
        ])
        .to_string()))
    }

    pub fn initial_rows(&self, folder: &Path) -> Result<Vec<Value>> {
        let store = ProjectStore::open_existing(&self.database)?;
        verify_source(&store.conn, self)?;
        let db = rows(&store.conn, self.project_id)?;
        let file = files::glossary(folder)?;
        if !file.is_empty() && !db.is_empty() && mirror::signature(&file) != mirror::signature(&db)
        {
            return Err("project glossary file and SQLite mirror disagree".into());
        }
        mirror::normalized(if file.is_empty() { &db } else { &file })
    }

    /// Validate both current mirrors against the captured initial or intended
    /// terminal rows. Either prior partial commit can be resumed from the queue.
    pub fn promote(&self, folder: &Path, export: &GlossaryExport) -> Result<Value> {
        if export.scope() != self.scope(folder, export.mode())? {
            return Err("project promotion scope mismatch".into());
        }
        let mut store = ProjectStore::open_existing(&self.database)?;
        let current = files::glossary(folder)?;
        let mut generated = files::generation_map(folder)?;
        mirror::check_file(&current, export)?;
        let tx = store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        verify_source(&tx, self)?;
        let db = rows(&tx, self.project_id)?;
        mirror::check(&db, export)?;
        let indexes = indexes(export.paths());
        let target = mirror::signature(export.rows());
        if mirror::signature(&db) != target {
            mirror::replace(&tx, self.project_id, &target)?;
        }
        for index in &indexes {
            tx.execute(
                "INSERT OR IGNORE INTO project_glossary_chapters
                 (project_id,project_source_id,source_chapter_index) VALUES (?,?,?)",
                params![self.project_id, self.source_id, index],
            )?;
        }
        tx.commit()?;
        // Cross-resource atomicity is not assumed. The saved terminal snapshot
        // is the replay source if a later file replacement fails.
        files::write_glossary(folder, export.rows())?;
        generated.extend(export.paths().iter().cloned());
        files::write_map(folder, &generated)?;
        Ok(
            json!({"status":"GLOSSARY_PROJECT_SAVED","terms":target.len(),
            "history_rows":export.rows().len(),"covered_paths":export.paths().len(),
            "covered_indexes":indexes}),
        )
    }
}

fn verify_source(conn: &Connection, target: &GlossaryProject) -> Result<()> {
    let valid: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM project_sources ps JOIN projects p ON p.id=ps.project_id
         WHERE ps.id=? AND p.id=?)",
        params![target.source_id, target.project_id],
        |row| row.get(0),
    )?;
    if !valid {
        return Err("project source binding not found".into());
    }
    Ok(())
}

fn rows(conn: &Connection, project: i64) -> Result<Vec<Value>> {
    query(conn,
        "SELECT original,rus,note FROM project_glossary WHERE project_id=? ORDER BY original COLLATE NOCASE ASC,original ASC",
        [project],
    )
}

fn indexes(paths: &[String]) -> BTreeSet<i64> {
    paths
        .iter()
        .filter_map(|path| {
            let name = path.rsplit(['/', '\\']).next()?;
            let n = name.strip_prefix("chapter_")?.strip_suffix(".xhtml")?;
            if n.is_empty() || !n.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            }
            n.parse::<i64>().ok().filter(|n| *n > 0)
        })
        .collect()
}

#[cfg(test)]
mod tests;
