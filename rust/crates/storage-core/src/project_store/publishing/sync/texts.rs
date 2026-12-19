//! Bounded text collection; error results never destroy old saved HTML.
use super::scope::{self, SyncScope};
use crate::{
    project_store::base::{changed, one, query, ProjectStore},
    Result,
};
use fuul_source_core::rulate_snapshot::inspect;
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::collections::HashSet;

#[derive(Clone, Debug)]
pub struct TextTarget {
    row: Value,
}
impl TextTarget {
    pub fn id(&self) -> i64 {
        self.row["rulate_chapter_id"].as_i64().unwrap_or(0)
    }
    pub fn url(&self) -> &str {
        self.row["chapter_url"].as_str().unwrap_or("")
    }
}
pub enum TextObservation {
    Saved(TextTarget, String),
    Failed(TextTarget, String),
}
impl TextObservation {
    fn target(&self) -> &TextTarget {
        match self {
            Self::Saved(t, _) | Self::Failed(t, _) => t,
        }
    }
}

fn checked_target(
    conn: &Connection,
    scope: &SyncScope,
    target: &TextTarget,
    seen: &mut HashSet<i64>,
) -> Result<i64> {
    let id = target.id();
    if id <= 0
        || !seen.insert(id)
        || target.url() != format!("https://tl.rulate.ru/book/{}/{id}", scope.book)
    {
        return Err("invalid or duplicate sync target".into());
    }
    let row = one(
        conn,
        "SELECT * FROM rulate_chapters WHERE project_id=? AND rulate_chapter_id=?",
        params![scope.project, id],
    )?;
    if row != target.row
        || row["last_error"]
            .as_str()
            .is_some_and(|s| s.starts_with("RULATE_REUPLOAD_UNCERTAIN"))
    {
        return Err("stale chapter observation".into());
    }
    Ok(id)
}

impl ProjectStore {
    pub fn rulate_text_targets(&self, scope: &SyncScope) -> Result<Vec<TextTarget>> {
        scope::current(&self.conn, scope)?;
        let rows = query(
            &self.conn,
            "SELECT * FROM rulate_chapters WHERE project_id=?
            AND NOT(sync_status='synced' AND text_len>0)
            AND last_error NOT LIKE 'RULATE_REUPLOAD_UNCERTAIN%' ORDER BY toc_order,id",
            [scope.project],
        )?;
        Ok(rows.into_iter().map(|row| TextTarget { row }).collect())
    }

    pub fn rulate_sync_counts(&self, project: i64) -> Result<Value> {
        one(
            &self.conn,
            "SELECT COUNT(*) AS total,
            COALESCE(SUM(sync_status='synced' AND text_len>0),0) AS synced,
            COALESCE(SUM(sync_status='error'),0) AS failed FROM rulate_chapters WHERE project_id=?",
            [project],
        )
    }

    pub fn apply_rulate_text_batch(
        &mut self,
        scope: &SyncScope,
        observations: &[TextObservation],
    ) -> Result<Value> {
        if observations.len() > 25 {
            return Err("text batch exceeds limit".into());
        }
        if observations.is_empty() {
            return Ok(json!({"synced":0,"failed":0}));
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        scope::current(&tx, scope)?;
        let mut seen = HashSet::new();
        let mut synced = 0;
        let mut failed = 0;
        for result in observations {
            let id = checked_target(&tx, scope, result.target(), &mut seen)?;
            match result {
                TextObservation::Saved(_, html) => {
                    let report = inspect(html);
                    if report["suspicious"] != false || report["text_compact"] == "a" {
                        return Err("unsafe chapter text".into());
                    }
                    changed(tx.execute("UPDATE rulate_chapters SET chapter_html=?,text_len=?,sync_status='synced',
                        last_error='',fetched_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
                        WHERE project_id=? AND rulate_chapter_id=?",params![html,html.chars().count() as i64,scope.project,id])?,
                        "chapter text settlement lost")?;
                    synced += 1;
                }
                TextObservation::Failed(_, error) => {
                    let message = error.chars().take(4000).collect::<String>();
                    changed(tx.execute("UPDATE rulate_chapters SET sync_status='error',last_error=?,updated_at=CURRENT_TIMESTAMP
                        WHERE project_id=? AND rulate_chapter_id=?",params![message,scope.project,id])?,
                        "chapter failure settlement lost")?;
                    failed += 1;
                }
            }
        }
        super::super::commit::refresh(&tx, scope.project)?;
        tx.commit()?;
        Ok(json!({"synced":synced,"failed":failed}))
    }
}
