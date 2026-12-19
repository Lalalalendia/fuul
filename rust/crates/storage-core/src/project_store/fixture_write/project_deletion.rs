//! Explicit local project deletion, backed by a verified fresh database snapshot.
use super::{session::FixtureWriteSession, startup};
use crate::{archive, project_store::automation_queue, Result};
use rusqlite::{params, Connection, TransactionBehavior};
use std::{
    collections::BTreeSet,
    time::{SystemTime, UNIX_EPOCH},
};

const MAX_BATCH: usize = 512;

fn check_scope(conn: &Connection, account: i64, project: i64, url: &str) -> Result<()> {
    if account <= 0 || project <= 0 || url.trim().is_empty() {
        return Err("invalid project delete scope".into());
    }
    let valid: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM projects WHERE account_id=?1 AND id=?2 AND rulate_url=?3)",
        params![account, project, url],
        |r| r.get(0),
    )?;
    if !valid {
        return Err("project ownership or URL changed".into());
    }
    // Preserve recoverable remote receipts. A project can be deleted after
    // pending publication/translation is reconciled, not while it is uncertain.
    let pending: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM source_chapters c
           JOIN project_sources s ON s.id=c.project_source_id
           WHERE s.project_id=?1 AND (c.publish_status='publishing'
             OR c.publish_error LIKE 'RULATE_CREATE_UNCERTAIN%'
             OR c.translation_status='translating'))
         OR EXISTS(SELECT 1 FROM boosty_posts WHERE project_id=?1
           AND status IN ('publishing','uncertain'))
         OR EXISTS(SELECT 1 FROM chapter_ads a WHERE a.last_error LIKE 'AD_WRITE_UNCERTAIN%'
           AND (a.owner_project_id=?1 OR EXISTS(SELECT 1 FROM chapter_ad_projects m
             WHERE m.chapter_ad_id=a.id AND m.advertised_project_id=?1)))",
        [project],
        |r| r.get(0),
    )?;
    if pending {
        return Err("resolve unfinished remote operations before deleting project".into());
    }
    // Refuse to invalidate any unfinished automation plan (legacy or native).
    let active: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM automation_runs WHERE status IN ('running','paused','failed'))",
        [],
        |r| r.get(0),
    )?;
    if active {
        return Err("finish or cancel the retained automation queue first".into());
    }
    Ok(())
}

fn delete_scoped(conn: &Connection, account: i64, project: i64, url: &str) -> Result<()> {
    check_scope(conn, account, project, url)?;
    if conn.query_row("PRAGMA foreign_keys", [], |r| r.get::<_, i64>(0))? != 1 {
        return Err("foreign keys must be enabled for project deletion".into());
    }
    // Surviving ads that referenced the removed local project need a later refresh.
    conn.execute(
        "UPDATE chapter_ads SET needs_regen=1,updated_at=CURRENT_TIMESTAMP
         WHERE id IN (SELECT chapter_ad_id FROM chapter_ad_projects WHERE advertised_project_id=?1)",
        [project],
    )?;
    if conn.execute(
        "DELETE FROM projects WHERE account_id=?1 AND id=?2 AND rulate_url=?3",
        params![account, project, url],
    )? != 1
    {
        return Err("unexpected project deletion count".into());
    }
    Ok(())
}

fn verified_backup(root: &std::path::Path, timestamp: &str) -> Result<()> {
    // The ordinary writer lease is held for backup, verification and delete.
    // No startup copy and no remote operation is needed.
    let dir = startup::backup_directory(root)?;
    let nonce = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
    let unique = format!("{}_{nonce}", std::process::id());
    let stage = root.with_file_name(format!("fuul-delete-stage-{unique}"));
    let target = dir.join(format!("db_pre_delete_{unique}.zip"));
    let backup = archive::create_backup(
        root,
        &stage,
        &target,
        "pre_delete_projects",
        timestamp,
        timestamp,
    )?;
    let verified = archive::verify_archive(&target)?;
    if verified != backup["manifest"]
        || !backup["cleanup_warning"].is_null()
        || !archive::entries(&verified)?
            .iter()
            .any(|entry| entry["path"] == "projects.sqlite3")
    {
        return Err("fresh verified project database backup required".into());
    }
    Ok(())
}

fn batch_entries(conn: &Connection, account: i64, ids: &[i64]) -> Result<Vec<(i64, String)>> {
    if account <= 0
        || ids.is_empty()
        || ids.len() > MAX_BATCH
        || ids.iter().any(|id| *id <= 0)
        || ids.iter().copied().collect::<BTreeSet<_>>().len() != ids.len()
    {
        return Err("invalid or duplicate local deletion selection".into());
    }
    let mut entries = Vec::with_capacity(ids.len());
    for id in ids {
        let url: String = conn.query_row(
            "SELECT rulate_url FROM projects WHERE id=?1 AND account_id=?2",
            params![id, account],
            |r| r.get(0),
        )?;
        check_scope(conn, account, *id, &url)?;
        entries.push((*id, url));
    }
    Ok(entries)
}

fn delete_batch(conn: &Connection, account: i64, entries: &[(i64, String)]) -> Result<()> {
    for (id, url) in entries {
        check_scope(conn, account, *id, url)?;
    }
    for (id, url) in entries {
        delete_scoped(conn, account, *id, url)?;
    }
    Ok(())
}

impl FixtureWriteSession {
    pub fn delete_local_projects(
        &mut self,
        account: i64,
        ids: &[i64],
        timestamp: &str,
    ) -> Result<()> {
        if !self.writes_available() {
            return Err("profile recovery required".into());
        }
        automation_queue::require_no_retained_batch(&self.root.join("projects.sqlite3"))?;
        let entries = batch_entries(&self.store.conn, account, ids)?;
        verified_backup(&self.root, timestamp)?;
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        delete_batch(&tx, account, &entries)?;
        tx.commit()?;
        Ok(())
    }

    pub fn delete_local_project(
        &mut self,
        account: i64,
        project: i64,
        url: &str,
        timestamp: &str,
    ) -> Result<()> {
        if !self.writes_available() {
            return Err("profile recovery required".into());
        }
        automation_queue::require_no_retained_batch(&self.root.join("projects.sqlite3"))?;
        check_scope(&self.store.conn, account, project, url)?;
        verified_backup(&self.root, timestamp)?;
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        delete_scoped(&tx, account, project, url)?;
        tx.commit()?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_owner_delete_cascades_and_preserves_other_project() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "PRAGMA foreign_keys=ON;
             CREATE TABLE projects(id INTEGER PRIMARY KEY,account_id INTEGER,rulate_url TEXT);
             CREATE TABLE project_sources(id INTEGER PRIMARY KEY,project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE);
             CREATE TABLE source_chapters(project_source_id INTEGER REFERENCES project_sources(id) ON DELETE CASCADE,
                publish_status TEXT,publish_error TEXT,translation_status TEXT);
             CREATE TABLE boosty_posts(project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,status TEXT);
             CREATE TABLE automation_runs(status TEXT);
             CREATE TABLE chapter_ads(id INTEGER PRIMARY KEY,owner_project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
                last_error TEXT,needs_regen INTEGER,updated_at TEXT);
             CREATE TABLE chapter_ad_projects(chapter_ad_id INTEGER REFERENCES chapter_ads(id) ON DELETE CASCADE,
                advertised_project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE);
             INSERT INTO projects VALUES(1,7,'a'),(2,8,'b'),(3,7,'c');
             INSERT INTO chapter_ads VALUES(1,2,'',0,'');
             INSERT INTO chapter_ad_projects VALUES(1,1);
             INSERT INTO project_sources VALUES(11,1),(22,2);
             INSERT INTO source_chapters VALUES(11,'','',''),(22,'','','');",
        )
        .unwrap();
        assert!(delete_scoped(&conn, 8, 1, "a").is_err());
        assert!(delete_scoped(&conn, 7, 1, "b").is_err());
        conn.execute("INSERT INTO automation_runs VALUES('paused')", [])
            .unwrap();
        assert!(delete_scoped(&conn, 7, 1, "a").is_err());
        conn.execute("DELETE FROM automation_runs", []).unwrap();
        conn.execute(
            "UPDATE source_chapters SET publish_status='publishing' WHERE project_source_id=11",
            [],
        )
        .unwrap();
        assert!(delete_scoped(&conn, 7, 1, "a").is_err());
        conn.execute(
            "UPDATE source_chapters SET publish_status='' WHERE project_source_id=11",
            [],
        )
        .unwrap();
        assert!(batch_entries(&conn, 7, &[1, 2]).is_err());
        assert!(batch_entries(&conn, 7, &[1, 1]).is_err());
        conn.execute("UPDATE chapter_ads SET last_error='AD_WRITE_UNCERTAIN'", [])
            .unwrap();
        assert!(batch_entries(&conn, 7, &[1, 3]).is_err());
        conn.execute("UPDATE chapter_ads SET last_error=''", [])
            .unwrap();
        let entries = batch_entries(&conn, 7, &[1, 3]).unwrap();
        let tx = conn.unchecked_transaction().unwrap();
        delete_batch(&tx, 7, &entries).unwrap();
        tx.commit().unwrap();
        let regen: i64 = conn
            .query_row("SELECT needs_regen FROM chapter_ads WHERE id=1", [], |r| {
                r.get(0)
            })
            .unwrap();
        assert_eq!(regen, 1);
        let left: i64 = conn
            .query_row("SELECT id FROM projects", [], |r| r.get(0))
            .unwrap();
        let chapter: i64 = conn
            .query_row("SELECT project_source_id FROM source_chapters", [], |r| {
                r.get(0)
            })
            .unwrap();
        assert_eq!((left, chapter), (2, 22));
    }
}
