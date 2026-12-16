//! Pure monitor intent and exact target derivation; no SQLite writes.
use super::review::{due, fingerprint};
use crate::{project_store::workspace_exchange::Scope, Result};
use fuul_source_core::{reader_page::TocEntry, source_monitor as policy};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Intent {
    version: u8,
    pub(super) scope: Scope,
    pub(super) before: Value,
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

pub(super) fn rows(value: &Value) -> Result<&Vec<Value>> {
    value
        .as_array()
        .ok_or_else(|| "missing monitor rows".into())
}

pub(super) fn checked(now: i64) -> Result<String> {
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
        source["last_new_chapters"] = json!(pending
            .checked_add(plan.appended.len() as i64)
            .ok_or("monitor chapter count overflow")?);
        Ok(Endpoints { source, catalog })
    }
}

pub(super) fn retry_time(count: i64, now: i64) -> Result<String> {
    policy::failure_next_check_at(count, now).ok_or_else(|| "invalid retry time".into())
}
