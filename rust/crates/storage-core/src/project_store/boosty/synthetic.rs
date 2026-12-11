//! Register the legacy synthetic file source only when saving a remote-only plan.
mod catalog;

use super::plan::merge_plan;
use crate::{
    project_store::base::{one, query, ProjectStore},
    Result,
};
use fuul_source_core::{boosty::PlannedPost, file_identity::imported_translation_identity};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::Value;
use std::path::Path;

fn existing_source(conn: &Connection, project: i64, identity: &Value) -> Result<Option<Value>> {
    let rows = query(
        conn,
        "SELECT * FROM project_sources WHERE project_id=? AND domain='file' AND external_book_id=?",
        params![
            project,
            identity["external_book_id"]
                .as_str()
                .ok_or("missing file identity")?
        ],
    )?;
    if rows.len() > 1 {
        return Err("ambiguous synthetic Boosty project source".into());
    }
    Ok(rows.into_iter().next())
}

fn bind(conn: &Connection, project: i64, book: i64, identity: &Value) -> Result<i64> {
    if let Some(row) = existing_source(conn, project, identity)? {
        if row["source_book_id"] != book {
            return Err("synthetic Boosty catalog identity mismatch".into());
        }
        let id = row["id"].as_i64().ok_or("invalid synthetic source")?;
        conn.execute("UPDATE project_sources SET auto_check=0,next_check_at='',updated_at=CURRENT_TIMESTAMP WHERE id=? AND auto_check<>0",[id])?;
        return Ok(id);
    }
    let first = one(
        conn,
        "SELECT id FROM project_sources WHERE project_id=? LIMIT 1",
        [project],
    )?
    .is_null();
    conn.execute("INSERT INTO project_sources(project_id,source_book_id,source_url,domain,external_book_id,toc_count,is_primary,auto_check)
        VALUES(?,?,?,'file',?,0,?,0)",params![project,book,
            identity["source_url"].as_str().ok_or("missing file URL")?,
            identity["external_book_id"].as_str().ok_or("missing file identity")?,i64::from(first)])?;
    Ok(conn.last_insert_rowid())
}

fn rebind(posts: &[PlannedPost], source: i64) -> Vec<PlannedPost> {
    posts
        .iter()
        .cloned()
        .map(|mut post| {
            post.project_source_id = source;
            for chapter in &mut post.chapters {
                chapter.project_source_id = source;
            }
            post
        })
        .collect()
}

fn validate_pending(project: i64, posts: &[PlannedPost]) -> Result<()> {
    let first = posts.first().ok_or("empty snapshot plan")?;
    if project <= 0
        || posts.iter().any(|post| {
            post.project_id != project
                || post.account_id != first.account_id
                || post.project_source_id != 0
                || post.chapters.iter().any(|c| c.project_source_id != 0)
        })
    {
        return Err("mixed or invalid snapshot preview scope".into());
    }
    Ok(())
}

impl ProjectStore {
    /// Save a preview with no local source. The existing China catalog is
    /// explicitly supplied; never create a database or fabricate original text.
    /// A catalog registration is idempotent and can survive a failed queue
    /// transaction. The project-source binding and queue commit together.
    pub fn save_boosty_preview(
        &mut self,
        project: i64,
        posts: &[PlannedPost],
        catalog_db: &Path,
    ) -> Result<Vec<Value>> {
        if posts.iter().all(|p| p.project_source_id > 0) {
            return self.merge_boosty_plan(project, posts);
        }
        validate_pending(project, posts)?;
        let identity = imported_translation_identity(catalog_db, project)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let row = one(&tx, "SELECT title_ru FROM projects WHERE id=?", [project])?;
        let title = row["title_ru"].as_str().ok_or("unknown Boosty project")?;
        let book = catalog::ensure(catalog_db, &identity, project, title)?;
        let source = bind(&tx, project, book, &identity)?;
        let rebound = rebind(posts, source);
        merge_plan(&tx, project, &rebound, posts[0].account_id)?;
        tx.commit()?;
        self.boosty_posts(project)
    }
}
