//! Review exact existing chapter targets and selected advertising cards.
use super::plan::AdTask;
use crate::{
    open_read_only,
    project_store::{base::one, ProjectStore},
    Result,
};
use fuul_source_core::chapter_context::sha;
use rusqlite::params;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{collections::BTreeSet, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AdMaintenanceRequest {
    pub mode: String,
    pub ids: Vec<i64>,
    pub delay_seconds: f64,
}

fn targets(
    store: &ProjectStore,
    project: i64,
    request: &AdMaintenanceRequest,
) -> Result<Vec<Value>> {
    let ids = request.ids.iter().copied().collect::<BTreeSet<_>>();
    if !matches!(request.mode.as_str(), "selected" | "all" | "free" | "regen")
        || !request.delay_seconds.is_finite()
        || !(0.0..=3600.0).contains(&request.delay_seconds)
        || ids.len() != request.ids.len()
        || ids.iter().any(|id| *id <= 0)
        || (request.mode == "selected") == ids.is_empty()
    {
        return Err("invalid existing advertisement selection".into());
    }
    let rows = store.ad_targets(project, &request.mode, &request.ids)?;
    if rows.is_empty() || rows.len() > 32 || request.mode == "selected" && rows.len() != ids.len() {
        return Err("select 1 to 32 existing chapter targets in this book".into());
    }
    Ok(rows)
}

pub(super) fn task_review(store: &ProjectStore, task: &AdTask) -> Result<Value> {
    let prior = one(
        &store.conn,
        "SELECT id,ad_html,needs_regen,last_error,last_action FROM chapter_ads
         WHERE owner_project_id=?1 AND rulate_chapter_id=?2",
        params![task.owner, task.chapter],
    )?;
    if prior["last_error"]
        .as_str()
        .is_some_and(|s| s.starts_with("AD_WRITE_UNCERTAIN"))
    {
        return Err("previous advertisement mutation requires reconciliation".into());
    }
    let revision =
        sha(&json!([task.target, task.chosen, task.html, task.revision, prior]).to_string());
    let titles = task
        .chosen
        .iter()
        .map(|row| json!({"id":row["id"],"title":fuul_source_core::advertising::title(row)}))
        .collect::<Vec<_>>();
    Ok(
        json!({"id":task.chapter,"title":task.target["chapter_title"],
        "paid":task.target["is_paid"],"cards":titles,"revision":revision}),
    )
}

impl ProjectStore {
    pub fn review_ad_maintenance(
        &self,
        account: i64,
        project: i64,
        request: &AdMaintenanceRequest,
    ) -> Result<(Vec<AdTask>, Value)> {
        let scope = self.sync_scope(project, account)?;
        let rows = targets(self, project, request)?;
        let mut tasks = Vec::new();
        let mut items = Vec::new();
        for row in rows {
            let id = row["rulate_chapter_id"]
                .as_i64()
                .ok_or("missing chapter ID")?;
            let task = self.plan_chapter_ad(account, project, id)?;
            items.push(task_review(self, &task)?);
            tasks.push(task);
        }
        let fingerprint = sha(&json!([
            "FUUL_AD_MAINTENANCE_V1",
            account,
            project,
            scope.site_user,
            scope.book,
            request.mode,
            request.delay_seconds,
            items
        ])
        .to_string());
        Ok((
            tasks,
            json!({"fingerprint":fingerprint,"ready":true,"account":account,
            "project":project,"book":scope.book,"site_user":scope.site_user,"items":items}),
        ))
    }
}

pub fn preview_ad_maintenance(
    db: &Path,
    account: i64,
    project: i64,
    request: &AdMaintenanceRequest,
) -> Result<Value> {
    let store = ProjectStore {
        conn: open_read_only(db)?,
    };
    let tx = store.conn.unchecked_transaction()?;
    let (_, review) = store.review_ad_maintenance(account, project, request)?;
    tx.commit()?;
    Ok(review)
}
