//! Durable local state transitions around non-transactional remote mutations.
use super::plan::{
    current, PublicationItem, PublicationPlan, PublicationTarget, CREATE_UNCERTAIN, PENDING,
};
use crate::{
    project_store::base::{changed, ProjectStore},
    Result,
};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::Value;

fn remote(row: &Value) -> i64 {
    row["rulate_chapter_id"].as_i64().unwrap_or(0).max(0)
}

pub(super) fn publishing(row: &Value) -> Result<()> {
    if row["publish_status"] != "publishing" {
        return Err("publication not started".into());
    }
    Ok(())
}

pub(super) fn unique_remote(
    conn: &Connection,
    target: &PublicationTarget,
    item: &PublicationItem,
    id: i64,
) -> Result<()> {
    if id <= 0 {
        return Err("invalid remote chapter ID".into());
    }
    let conflict: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM source_chapters WHERE project_source_id=?1 AND chapter_index<>?2 AND rulate_chapter_id=?3)
         OR EXISTS(SELECT 1 FROM source_rulate_links WHERE project_source_id=?1 AND
          ((source_chapter_index=?2 AND rulate_chapter_id<>?3) OR (source_chapter_index<>?2 AND rulate_chapter_id=?3)))",
        params![target.source,item.index,id], |r| r.get(0))?;
    if conflict {
        return Err("conflicting source/remote chapter mapping".into());
    }
    Ok(())
}

fn begin_one(conn: &Connection, target: &PublicationTarget, item: &PublicationItem) -> Result<()> {
    let row = current(conn, target, item)?;
    if remote(&row) != item.remote_id {
        return Err("publication plan remote ID changed".into());
    }
    if remote(&row) == 0 {
        if row["publish_error"]
            .as_str()
            .unwrap_or("")
            .starts_with(CREATE_UNCERTAIN)
            || (row["publish_status"] == "publishing" && row["publish_error"] != PENDING)
        {
            return Err("unresolved remote create".into());
        }
        let linked: bool = conn.query_row("SELECT EXISTS(SELECT 1 FROM source_rulate_links WHERE project_source_id=? AND source_chapter_index=?)",
            params![target.source,item.index], |r|r.get(0))?;
        if linked {
            return Err("source already has remote link but no chapter ID".into());
        }
    } else {
        unique_remote(conn, target, item, item.remote_id)?;
    }
    changed(conn.execute("UPDATE source_chapters SET publish_status='publishing',publish_error=?,updated_at=CURRENT_TIMESTAMP WHERE project_source_id=? AND chapter_index=?",
        params![PENDING,target.source,item.index])?,"publication begin failed")
}

impl ProjectStore {
    pub fn begin_publication(&mut self, plan: &PublicationPlan, allow_gaps: bool) -> Result<()> {
        if plan.items.is_empty() || (!plan.gaps.is_empty() && !allow_gaps) {
            return Err("no ready chapters or unresolved publication gaps".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        for item in &plan.items {
            begin_one(&tx, &plan.target, item)?;
        }
        tx.commit()?;
        Ok(())
    }

    pub fn publication_remote(
        &self,
        target: &PublicationTarget,
        item: &PublicationItem,
    ) -> Result<i64> {
        let row = current(&self.conn, target, item)?;
        publishing(&row)?;
        let id = remote(&row);
        if id > 0 {
            unique_remote(&self.conn, target, item, id)?;
        } else if row["publish_error"] != PENDING {
            return Err("remote create is uncertain".into());
        }
        Ok(id)
    }

    /// Write intent before clicking any create form. A crash or lost remote
    /// response cannot silently permit a second create on the next launch.
    pub fn start_remote_create(
        &mut self,
        target: &PublicationTarget,
        item: &PublicationItem,
    ) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let row = current(&tx, target, item)?;
        publishing(&row)?;
        if remote(&row) != 0 || row["publish_error"] != PENDING {
            return Err("remote create is not safe to start".into());
        }
        changed(tx.execute("UPDATE source_chapters SET publish_error=?,updated_at=CURRENT_TIMESTAMP WHERE project_source_id=? AND chapter_index=?",
            params![CREATE_UNCERTAIN,target.source,item.index])?,"create intent not recorded")?;
        tx.commit()?;
        Ok(())
    }

    pub fn record_remote_created(
        &mut self,
        target: &PublicationTarget,
        item: &PublicationItem,
        id: i64,
    ) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let row = current(&tx, target, item)?;
        publishing(&row)?;
        unique_remote(&tx, target, item, id)?;
        if remote(&row) == id && row["publish_error"] == PENDING {
            return Ok(());
        }
        if remote(&row) != 0 || row["publish_error"] != CREATE_UNCERTAIN {
            return Err("invalid create receipt scope".into());
        }
        changed(tx.execute("UPDATE source_chapters SET rulate_chapter_id=?,publish_error=?,updated_at=CURRENT_TIMESTAMP WHERE project_source_id=? AND chapter_index=?",
            params![id,PENDING,target.source,item.index])?,"remote ID not recorded")?;
        tx.commit()?;
        Ok(())
    }

    /// Preserve the unknown-create marker even after failure or stop.
    pub fn finish_publication_item(
        &mut self,
        target: &PublicationTarget,
        item: &PublicationItem,
        stopped: bool,
        error: &str,
    ) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let row = current(&tx, target, item)?;
        publishing(&row)?;
        let error = if remote(&row) == 0
            && row["publish_error"]
                .as_str()
                .unwrap_or("")
                .starts_with(CREATE_UNCERTAIN)
        {
            format!("{CREATE_UNCERTAIN}: {error}")
        } else {
            error.to_owned()
        };
        changed(tx.execute("UPDATE source_chapters SET publish_status=?,publish_error=?,updated_at=CURRENT_TIMESTAMP WHERE project_source_id=? AND chapter_index=?",
            params![if stopped {"stopped"} else {"failed"},error,target.source,item.index])?,"publication terminal state not recorded")?;
        tx.commit()?;
        Ok(())
    }
}
