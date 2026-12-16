//! Journal both endpoints, validate them before mutation, replay only exact endpoints.
use super::{
    catalog,
    review::{due, fingerprint, snapshot, source_row},
};
use crate::{
    monitor_journal,
    project_store::{base::ProjectStore, workspace_exchange::Scope},
    Result,
};
use fuul_source_core::{reader_page::TocEntry, source_monitor as policy};
use rusqlite::{params, Connection, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::Path;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Intent {
    version: u8,
    scope: Scope,
    before: Value,
    remote: Vec<Value>,
    now: i64,
    hours: i64,
}

pub(super) struct Endpoints {
    pub(super) source: Value,
    pub(super) catalog: Value,
}

fn entries(rows: &[Value]) -> Result<Vec<TocEntry>> {
    rows.iter()
        .enumerate()
        .map(|(i, row)| {
            if row["index"].as_u64() != Some(i as u64 + 1) {
                return Err("invalid ordered monitor entry".into());
            }
            Ok(TocEntry {
                title: row["title"].as_str().ok_or("missing title")?.into(),
                url: row["url"].as_str().ok_or("missing chapter URL")?.into(),
            })
        })
        .collect()
}

fn rows(value: &Value) -> Result<&Vec<Value>> {
    value.as_array().ok_or_else(|| "missing monitor rows".into())
}

fn checked(now: i64) -> Result<String> {
    policy::utc_iso(now).ok_or_else(|| "invalid monitor time".into())
}

fn interval(hours: i64) -> Result<()> {
    if !matches!(hours, 1 | 3 | 6 | 12 | 24) {
        return Err("invalid monitor interval".into());
    }
    Ok(())
}

impl Intent {
    pub(super) fn new(
        scope: Scope,
        before: Value,
        remote: Vec<Value>,
        now: i64,
        hours: i64,
    ) -> Self {
        Self {
            version: 1,
            scope,
            before,
            remote,
            now,
            hours,
        }
    }

    pub(super) fn endpoints(&self) -> Result<Endpoints> {
        interval(self.hours)?;
        let checked = checked(self.now)?;
        let old_source = &self.before["source"];
        let old_catalog = &self.before["catalog"];
        due(old_source, &checked)?;
        if self.version != 1
            || self.before["scope"] != json!(self.scope)
            || self.before["toc"] != old_catalog["toc"]
            || self.before["fingerprint"] != fingerprint(self.scope, old_source, old_catalog)
        {
            return Err("invalid monitor recovery intent".into());
        }
        let old = rows(&old_catalog["toc"])?;
        let count = old_source["toc_count"].as_u64().ok_or("missing count")?;
        let plan = policy::plan_append(&entries(old)?, &entries(&self.remote)?, count as usize)?;
        let mut catalog = old_catalog.clone();
        let mut target = old.clone();
        for row in &self.remote[old.len()..] {
            let mut item = row.clone();
            item["source_url"] = old_source["source_url"].clone();
            target.push(item);
        }
        catalog["toc"] = json!(target);
        let book_count = old_catalog["binding"]["chapter_count"]
            .as_i64()
            .ok_or("missing book count")?;
        catalog["binding"]["chapter_count"] = json!(book_count.max(plan.count as i64));
        let next = policy::success_next_check_at(self.scope.source, self.hours, self.now)
            .ok_or("invalid next monitor time")?;
        let mut source = old_source.clone();
        source["toc_count"] = json!(plan.count);
        source["last_checked_at"] = json!(checked);
        source["last_success_at"] = json!(checked);
        source["next_check_at"] = json!(next);
        source["last_toc_hash"] = json!(plan.digest);
        source["last_check_error"] = json!("");
        source["consecutive_errors"] = json!(0);
        let pending = old_source["last_new_chapters"].as_i64().unwrap_or(0);
        source["last_new_chapters"] = json!(
            pending
                .checked_add(plan.appended.len() as i64)
                .ok_or("monitor chapter count overflow")?
        );
        Ok(Endpoints { source, catalog })
    }
}

fn endpoint(current: &Value, before: &Value, target: &Value) -> Result<bool> {
    if current == target {
        Ok(true)
    } else if current == before {
        Ok(false)
    } else {
        Err("monitor recovery endpoint changed independently".into())
    }
}

fn project_update(conn: &Connection, scope: Scope, source: &Value) -> Result<()> {
    let text = |key| source[key].as_str().ok_or("invalid monitor timestamp or hash");
    let number = |key| source[key].as_i64().ok_or("invalid monitor count");
    if conn.execute(
        "UPDATE project_sources SET toc_count=?1,last_checked_at=?2,last_success_at=?2,
         next_check_at=?3,last_toc_hash=?4,last_new_chapters=?5,consecutive_errors=0,
         last_check_error='',updated_at=CURRENT_TIMESTAMP WHERE id=?6",
        params![
            number("toc_count")?,
            text("last_checked_at")?,
            text("next_check_at")?,
            text("last_toc_hash")?,
            number("last_new_chapters")?,
            scope.source
        ],
    )? != 1
        || source_row(conn, scope)? != *source
    {
        return Err("monitor project readback mismatch".into());
    }
    Ok(())
}

pub(super) fn apply(store: &mut ProjectStore, root: &Path, intent: &Intent) -> Result<()> {
    let target = intent.endpoints()?;
    let mut catalog_conn = catalog::open(root, true)?;
    store.conn.pragma_update(None, "synchronous", "FULL")?;
    let project_tx = store.conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let catalog_tx = catalog_conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let old_source = &intent.before["source"];
    let old_catalog = &intent.before["catalog"];
    let project_done = endpoint(
        &source_row(&project_tx, intent.scope)?,
        old_source,
        &target.source,
    )?;
    let catalog_done = endpoint(
        &catalog::snapshot(&catalog_tx, old_source)?,
        old_catalog,
        &target.catalog,
    )?;
    // Both endpoints must be recognized before changing either database.
    if !catalog_done {
        catalog::append(
            &catalog_tx,
            old_source,
            &target.catalog,
            rows(&old_catalog["toc"])?.len(),
        )?;
    }
    catalog_tx.commit()?;
    if !project_done {
        project_update(&project_tx, intent.scope, &target.source)?;
    }
    project_tx.commit()?;
    monitor_journal::finish(root)
}

pub(super) fn recover(store: &mut ProjectStore, root: &Path) -> Result<()> {
    if let Some(intent) = monitor_journal::read::<Intent>(root)? {
        apply(store, root, &intent)?;
    }
    Ok(())
}

pub(in crate::project_store) fn save(
    store: &mut ProjectStore,
    root: &Path,
    scope: Scope,
    before: &Value,
    remote: Vec<Value>,
    now: i64,
    hours: i64,
) -> Result<Value> {
    monitor_journal::require_clear(root)?;
    if snapshot(&store.conn, root, scope, &checked(now)?)? != *before {
        return Err("monitor review changed before save".into());
    }
    let intent = Intent::new(scope, before.clone(), remote, now, hours);
    let target = intent.endpoints()?;
    monitor_journal::write(root, &intent)?;
    apply(store, root, &intent)?;
    Ok(target.source)
}

pub(in crate::project_store) fn save_failure(
    store: &mut ProjectStore,
    root: &Path,
    scope: Scope,
    before: &Value,
    now: i64,
    error: &str,
) -> Result<Value> {
    monitor_journal::require_clear(root)?;
    let checked = checked(now)?;
    if snapshot(&store.conn, root, scope, &checked)? != *before {
        return Err("monitor review changed before recording failure".into());
    }
    let count = before["source"]["consecutive_errors"]
        .as_i64()
        .unwrap_or(0)
        .max(0)
        .saturating_add(1);
    let next = policy::failure_next_check_at(count, now).ok_or("invalid retry time")?;
    store.conn.pragma_update(None, "synchronous", "FULL")?;
    store.source_check_failure(scope.source, error, &checked, &next, count)?;
    source_row(&store.conn, scope)
}
