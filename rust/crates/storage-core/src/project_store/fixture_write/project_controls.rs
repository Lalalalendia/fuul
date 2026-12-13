//! Scoped local project-card writes. No source collection or remote publication.
use super::session::FixtureWriteSession;
use crate::Result;
use rusqlite::{params, Connection, TransactionBehavior};
use std::collections::BTreeSet;

const MAX_SELECTION: usize = 512;
const MAX_PAIRS: usize = 4096;

fn known_state(value: &str) -> bool {
    matches!(value, "active" | "completed" | "archive")
}

fn selection(ids: &[i64]) -> Result<BTreeSet<i64>> {
    if ids.is_empty() || ids.len() > MAX_SELECTION || ids.iter().any(|id| *id <= 0) {
        return Err("invalid or oversized chapter selection".into());
    }
    Ok(ids.iter().copied().collect())
}

fn source_scope(conn: &Connection, account: i64, project: i64, source: i64) -> Result<()> {
    if account < 0 || project <= 0 || source <= 0 {
        return Err("invalid chapter link scope".into());
    }
    let valid: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM project_sources s JOIN projects p ON p.id=s.project_id
          WHERE s.id=?1 AND p.id=?2 AND p.account_id=?3)",
        params![source, project, account],
        |row| row.get(0),
    )?;
    if !valid {
        return Err("source is outside selected project and account".into());
    }
    Ok(())
}

fn validate_remote(conn: &Connection, project: i64, ids: &BTreeSet<i64>) -> Result<()> {
    for id in ids {
        let exists: bool = conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM rulate_chapters
              WHERE project_id=?1 AND rulate_chapter_id=?2)",
            params![project, id],
            |row| row.get(0),
        )?;
        if !exists {
            return Err("selected Rulate chapter no longer exists in project snapshot".into());
        }
    }
    Ok(())
}

fn validate_local(conn: &Connection, source: i64, indexes: &BTreeSet<i64>) -> Result<()> {
    // The native TOC currently exposes only locally persisted chapter rows.
    for index in indexes {
        let exists: bool = conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM source_chapters
              WHERE project_source_id=?1 AND chapter_index=?2)",
            params![source, index],
            |row| row.get(0),
        )?;
        if !exists {
            return Err("selected source chapter no longer exists in local snapshot".into());
        }
    }
    Ok(())
}

fn add_links(
    conn: &Connection,
    project: i64,
    source: i64,
    local: &BTreeSet<i64>,
    remote: &BTreeSet<i64>,
) -> Result<()> {
    if local.len().saturating_mul(remote.len()) > MAX_PAIRS {
        return Err("manual chapter link pair budget exceeded".into());
    }
    validate_local(conn, source, local)?;
    let mut statement = conn.prepare(
        "INSERT OR IGNORE INTO source_rulate_links
          (project_id,project_source_id,source_chapter_index,rulate_chapter_id)
          VALUES(?1,?2,?3,?4)",
    )?;
    for index in local {
        for id in remote {
            statement.execute(params![project, source, index, id])?;
        }
    }
    Ok(())
}

fn remove_links(
    conn: &Connection,
    project: i64,
    source: i64,
    remote: &BTreeSet<i64>,
) -> Result<()> {
    let mut statement = conn.prepare(
        "DELETE FROM source_rulate_links
          WHERE project_id=?1 AND project_source_id=?2 AND rulate_chapter_id=?3",
    )?;
    for id in remote {
        statement.execute(params![project, source, id])?;
    }
    Ok(())
}

impl FixtureWriteSession {
    /// Compare the loaded lifecycle under the same immediate transaction.
    /// Preserve the original separate technical pipeline state.
    pub fn set_project_lifecycle(
        &mut self,
        account: i64,
        project: i64,
        expected: &str,
        state: &str,
    ) -> Result<()> {
        if account < 0 || project <= 0 || !known_state(expected) || !known_state(state) {
            return Err("invalid lifecycle transition".into());
        }
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let changed = tx.execute(
            "UPDATE projects SET lifecycle_status=?1,updated_at=CURRENT_TIMESTAMP
              WHERE id=?2 AND account_id=?3 AND lifecycle_status=?4",
            params![state, project, account, expected],
        )?;
        if changed != 1 {
            return Err("project lifecycle changed or project outside account".into());
        }
        tx.commit()?;
        Ok(())
    }

    /// Explicit N:M anchors on selected stored identities only. None removes
    /// selected Rulate anchors within the current source, not publication state.
    pub fn edit_chapter_links(
        &mut self,
        account: i64,
        project: i64,
        source: i64,
        local: Option<&[i64]>,
        remote: &[i64],
    ) -> Result<()> {
        let remote = selection(remote)?;
        let local = local.map(selection).transpose()?;
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        source_scope(&tx, account, project, source)?;
        validate_remote(&tx, project, &remote)?;
        match local {
            Some(local) => add_links(&tx, project, source, &local, &remote)?,
            None => remove_links(&tx, project, source, &remote)?,
        }
        tx.commit()?;
        Ok(())
    }
}
