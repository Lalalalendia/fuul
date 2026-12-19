//! Recover a lost create receipt without creating, deleting or publishing remotely.
use super::{
    plan::{
        current, prepare_item, ready, target, ChapterSelection, PublicationPlan, CREATE_UNCERTAIN,
    },
    state::unique_remote,
};
use crate::{
    project_store::base::{changed, one, ProjectStore},
    Result,
};
use rusqlite::{params, Connection, TransactionBehavior};
use serde::Deserialize;
use serde_json::Value;

#[derive(Clone, Copy, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RecoverySelection {
    pub source: i64,
    pub index: i64,
    pub remote: i64,
    pub paid: bool,
    pub delayed: bool,
}

fn uncertain(row: &Value) -> bool {
    ready(row)
        && row["rulate_chapter_id"].as_i64().unwrap_or(0) == 0
        && matches!(
            row["publish_status"].as_str(),
            Some("failed" | "stopped" | "publishing")
        )
        && row["publish_error"]
            .as_str()
            .is_some_and(|error| error.starts_with(CREATE_UNCERTAIN))
}

fn cached_candidate(conn: &Connection, plan: &PublicationPlan, id: i64) -> Result<()> {
    let item = &plan.items[0];
    let row = one(
        conn,
        "SELECT chapter_number,chapter_title FROM rulate_chapters
         WHERE project_id=?1 AND rulate_chapter_id=?2",
        params![plan.target.project, id],
    )?;
    if row["chapter_number"].as_i64() != Some(item.index)
        || row["chapter_title"].as_str().map(str::trim) != Some(item.title.trim())
    {
        return Err("synchronize TOC and inspect the exact remote chapter first".into());
    }
    unique_remote(conn, &plan.target, item, id)?;
    let conflict: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM source_chapters c JOIN project_sources s
          ON s.id=c.project_source_id WHERE s.project_id=?1 AND c.rulate_chapter_id=?2)
         OR EXISTS(SELECT 1 FROM source_rulate_links WHERE project_id=?1 AND
          (rulate_chapter_id=?2 OR (project_source_id=?3 AND source_chapter_index=?4)))",
        params![plan.target.project, id, plan.target.source, item.index],
        |row| row.get(0),
    )?;
    if conflict {
        return Err("remote chapter is already linked; inspect existing mappings".into());
    }
    Ok(())
}

impl ProjectStore {
    pub fn prepare_uncertain_recovery(
        &self,
        project: i64,
        account: i64,
        selection: RecoverySelection,
    ) -> Result<PublicationPlan> {
        let target = target(&self.conn, project, selection.source)?;
        if target.account != account || selection.index <= 0 || selection.remote <= 0 {
            return Err("invalid recovery scope".into());
        }
        let row = self.get_chapter(selection.source, selection.index)?;
        if !uncertain(&row) {
            return Err("chapter has no unresolved create receipt".into());
        }
        let item = prepare_item(
            &row,
            ChapterSelection {
                index: selection.index,
                paid: selection.paid,
                delayed: selection.delayed,
            },
        )?;
        let plan = PublicationPlan {
            target,
            items: vec![item],
            gaps: Vec::new(),
            skipped: Vec::new(),
        };
        cached_candidate(&self.conn, &plan, selection.remote)?;
        Ok(plan)
    }

    /// Caller must verify the live candidate under the ordinary write lease.
    /// This is a local ID receipt only, not a published status or a text write.
    pub fn attach_uncertain_receipt(&mut self, plan: &PublicationPlan, id: i64) -> Result<()> {
        if plan.items.len() != 1 || plan.items[0].remote_id != 0 || id <= 0 {
            return Err("invalid recovery plan".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let item = &plan.items[0];
        let row = current(&tx, &plan.target, item)?;
        if !uncertain(&row) {
            return Err("uncertain receipt changed".into());
        }
        cached_candidate(&tx, plan, id)?;
        let error = format!(
            "RULATE_RECOVERED_ID: {}",
            row["publish_error"].as_str().unwrap_or("")
        );
        changed(
            tx.execute(
                "UPDATE source_chapters SET rulate_chapter_id=?1,publish_status='stopped',
                 publish_error=?2,updated_at=CURRENT_TIMESTAMP
                 WHERE project_source_id=?3 AND chapter_index=?4",
                params![id, error, plan.target.source, item.index],
            )?,
            "recovered ID not recorded",
        )?;
        tx.commit()?;
        Ok(())
    }
}
