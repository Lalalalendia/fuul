//! Replace a positively confirmed full TOC atomically; protect missing and uncertain chapters.
mod reconcile;

use super::{
    metadata,
    scope::{self, SyncScope},
};
use crate::{
    project_store::base::{query, ProjectStore},
    Result,
};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::collections::BTreeSet;

fn field<'a>(v: &'a Value, k: &str) -> Result<&'a str> {
    v[k].as_str()
        .ok_or_else(|| format!("missing snapshot field {k}").into())
}

fn row_id(row: &Value, scope: &SyncScope, index: usize) -> Result<i64> {
    let id = row["rulate_chapter_id"]
        .as_i64()
        .filter(|v| *v > 0)
        .ok_or("invalid chapter ID")?;
    let url = format!("https://tl.rulate.ru/book/{}/{id}", scope.book);
    if row["chapter_url"] != url
        || row["toc_order"].as_u64() != Some(index as u64 + 1)
        || field(row, "chapter_title")?.trim().is_empty()
    {
        return Err("invalid normalized chapter identity/order".into());
    }
    Ok(id)
}

fn upsert(conn: &Connection, project: i64, id: i64, row: &Value) -> Result<()> {
    let number = if row["chapter_number"].is_null() {
        None
    } else {
        Some(
            row["chapter_number"]
                .as_i64()
                .ok_or("invalid chapter number")?,
        )
    };
    let paid = row["is_paid"].as_bool().ok_or("invalid paid flag")?;
    let delayed = row["is_delayed"].as_bool().ok_or("invalid delayed flag")?;
    conn.execute("INSERT INTO rulate_chapters(project_id,toc_order,rulate_chapter_id,chapter_number,
        chapter_title,chapter_url,is_paid,is_delayed,scheduled_at,scheduled_text,chapter_status)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(project_id,rulate_chapter_id) DO UPDATE SET toc_order=excluded.toc_order,
        chapter_number=excluded.chapter_number,chapter_title=excluded.chapter_title,chapter_url=excluded.chapter_url,
        is_paid=excluded.is_paid,is_delayed=excluded.is_delayed,scheduled_at=excluded.scheduled_at,
        scheduled_text=excluded.scheduled_text,chapter_status=excluded.chapter_status,updated_at=CURRENT_TIMESTAMP",
        params![project,row["toc_order"].as_i64().ok_or("invalid order")?,id,number,field(row,"chapter_title")?,
            field(row,"chapter_url")?,i64::from(paid),i64::from(delayed),field(row,"scheduled_at")?,
            field(row,"scheduled_text")?,field(row,"chapter_status")?])?;
    Ok(())
}

fn removed(conn: &Connection, project: i64, current: &BTreeSet<i64>) -> Result<Vec<i64>> {
    Ok(query(conn,"SELECT rulate_chapter_id FROM rulate_chapters WHERE project_id=? ORDER BY rulate_chapter_id",[project])?
        .into_iter().filter_map(|row|row["rulate_chapter_id"].as_i64())
        .filter(|id|!current.contains(id)).collect())
}

fn validate_removals(
    conn: &Connection,
    scope: &SyncScope,
    rows: &[Value],
    allow_removed: bool,
) -> Result<Vec<i64>> {
    let mut ids = BTreeSet::new();
    for (index, row) in rows.iter().enumerate() {
        if !ids.insert(row_id(row, scope, index)?) {
            return Err("duplicate snapshot chapter ID".into());
        }
    }
    let removed = removed(conn, scope.project, &ids)?;
    if !removed.is_empty() && (!allow_removed || rows.is_empty()) {
        return Err(
            "TOC shrink requires explicit confirmation; empty TOC cannot erase cache".into(),
        );
    }
    Ok(removed)
}

impl ProjectStore {
    /// Caller confirms stable full snapshot and explicit permission for removals.
    /// Even a successfully recognized empty page cannot silently erase known chapters.
    pub fn apply_rulate_snapshot(
        &mut self,
        scope: &SyncScope,
        snapshot: &Value,
        allow_removed: bool,
    ) -> Result<Value> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        scope::current(&tx, scope)?;
        let rows = scope::entries(snapshot)?;
        let removed = validate_removals(&tx, scope, rows, allow_removed)?;
        for (index, row) in rows.iter().enumerate() {
            upsert(&tx, scope.project, row_id(row, scope, index)?, row)?;
        }
        for id in &removed {
            reconcile::rescue(&tx, scope.project, *id)?;
        }
        let released = if allow_removed && !rows.is_empty() {
            reconcile::release(&tx, scope.project)?
        } else {
            0
        };
        metadata::apply(&tx, scope.project, snapshot)?;
        super::super::commit::refresh(&tx, scope.project)?;
        tx.commit()?;
        Ok(json!({"chapters":rows.len(),"removed":removed,"released":released}))
    }
}
