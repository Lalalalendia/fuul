//! Explicit per-chapter immutable advertising plan. No browser side effects.
use super::pool;
use crate::{
    project_store::base::{one, ProjectStore},
    Result,
};
use fuul_source_core::advertising::{build, pool_reason};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::collections::HashSet;

#[derive(Clone, Debug)]
pub struct AdTask {
    pub(super) owner: i64,
    pub(super) account: i64,
    pub(super) site_user: i64,
    pub(super) book: i64,
    pub(super) chapter: i64,
    pub(super) url: String,
    pub(super) html: String,
    pub(super) chosen: Vec<Value>,
    pub(super) revision: i64,
    pub(super) target: Value,
    pub(super) manual: bool,
}
impl AdTask {
    pub fn owner(&self) -> i64 {
        self.owner
    }
    pub fn account(&self) -> i64 {
        self.account
    }
    pub fn site_user(&self) -> i64 {
        self.site_user
    }
    pub fn book(&self) -> i64 {
        self.book
    }
    pub fn chapter(&self) -> i64 {
        self.chapter
    }
    pub fn url(&self) -> &str {
        &self.url
    }
    pub fn html(&self) -> &str {
        &self.html
    }
    pub fn chosen(&self) -> &[Value] {
        &self.chosen
    }
}
pub struct AdPlan {
    pub tasks: Vec<AdTask>,
    pub skipped: Vec<Value>,
}
fn selected(rows: &[Value], ids: &[i64]) -> Result<Vec<Value>> {
    let mut seen = HashSet::new();
    let mut result = Vec::new();
    for id in ids {
        if *id <= 0 || !seen.insert(*id) {
            return Err("invalid or duplicate advertised project".into());
        }
        let row = rows
            .iter()
            .find(|r| r["id"] == *id)
            .ok_or("advertised book outside account")?;
        if !pool_reason(row, "all", 0, true).is_empty() {
            return Err("advertised book is not eligible".into());
        }
        result.push(row.clone());
    }
    Ok(result)
}
fn task(
    conn: &Connection,
    account: &Value,
    owner: i64,
    target: Value,
    rows: &[Value],
    manual: bool,
) -> Result<AdTask> {
    let book = target["rulate_book_id"]
        .as_i64()
        .filter(|n| *n > 0)
        .ok_or("missing owner book ID")?;
    let chapter = target["rulate_chapter_id"]
        .as_i64()
        .filter(|n| *n > 0)
        .ok_or("missing chapter ID")?;
    let url = format!("https://tl.rulate.ru/book/{book}/{chapter}");
    if target["chapter_url"] != url {
        return Err("advertising chapter URL mismatch".into());
    }
    let aid = account["id"].as_i64().ok_or("invalid account")?;
    let owner_row = one(
        conn,
        "SELECT account_id,rulate_book_id FROM projects WHERE id=?",
        [owner],
    )?;
    if owner_row["account_id"] != aid || owner_row["rulate_book_id"] != book {
        return Err("owner identity mismatch".into());
    }
    let (html, chosen) = build(rows, &url, 4)?;
    if chosen.is_empty() || manual && chosen.len() != rows.len() {
        return Err("no eligible or distinct advertising covers".into());
    }
    Ok(AdTask {
        owner,
        account: aid,
        site_user: account["site_user_id"]
            .as_i64()
            .filter(|n| *n > 0)
            .ok_or("missing site identity")?,
        book,
        chapter,
        url,
        html,
        chosen,
        revision: account["ads_settings_revision"]
            .as_i64()
            .ok_or("missing pool revision")?,
        target,
        manual,
    })
}
pub(super) fn check(conn: &Connection, task: &AdTask) -> Result<()> {
    let account = pool::account(conn, task.account)?;
    if account["site_user_id"] != task.site_user
        || account["ads_settings_revision"] != task.revision
    {
        return Err("advertising account or settings changed".into());
    }
    let owner = one(
        conn,
        "SELECT account_id,rulate_book_id FROM projects WHERE id=?",
        [task.owner],
    )?;
    if owner["account_id"] != task.account || owner["rulate_book_id"] != task.book {
        return Err("owner identity changed".into());
    }
    let target = pool::targets(conn, task.owner)?
        .into_iter()
        .find(|r| r["rulate_chapter_id"] == task.chapter)
        .ok_or("chapter no longer in TOC")?;
    if target != task.target {
        return Err("advertising chapter metadata changed".into());
    }
    let rows = pool::projects(conn, task.account)?;
    let ids = task
        .chosen
        .iter()
        .map(|r| r["id"].as_i64().unwrap_or(0))
        .collect::<Vec<_>>();
    // Compare each saved card, not reshuffle an already selected subset.
    let live = selected(&rows, &ids)?;
    for (old, new) in task.chosen.iter().zip(live) {
        let (html, prepared) = build(&[new], &task.url, 1)?;
        if html.is_empty() || prepared.first() != Some(old) {
            return Err("advertised book changed".into());
        }
        if !task.manual
            && !pool_reason(
                old,
                old["ads_pool_mode"].as_str().unwrap_or(""),
                old["ads_new_min_book_id"].as_i64().unwrap_or(0),
                true,
            )
            .is_empty()
        {
            return Err("pool membership changed".into());
        }
    }
    Ok(())
}
impl ProjectStore {
    pub fn plan_chapter_ad(&self, account: i64, owner: i64, chapter: i64) -> Result<AdTask> {
        let a = pool::account(&self.conn, account)?;
        let rows = pool::projects(&self.conn, account)?;
        let target = pool::targets(&self.conn, owner)?
            .into_iter()
            .find(|r| r["rulate_chapter_id"] == chapter)
            .ok_or("chapter absent from TOC")?;
        task(
            &self.conn,
            &a,
            owner,
            target,
            &pool::candidates(&rows, owner, false),
            false,
        )
    }
    pub fn plan_bulk_ads(
        &self,
        account: i64,
        owners: &[i64],
        advertised: &[i64],
        position: &str,
    ) -> Result<AdPlan> {
        if owners.is_empty()
            || advertised.is_empty()
            || advertised.len() > 4
            || !matches!(position, "first" | "last")
        {
            return Err("invalid bulk ad selection".into());
        }
        let a = pool::account(&self.conn, account)?;
        let rows = pool::projects(&self.conn, account)?;
        let selected = selected(&rows, advertised)?;
        let mut seen = HashSet::new();
        let mut tasks = Vec::new();
        let mut skipped = Vec::new();
        for owner in owners {
            if !seen.insert(*owner) {
                continue;
            }
            if !rows.iter().any(|r| r["id"] == *owner) {
                return Err("owner book outside account".into());
            }
            let choices = selected
                .iter()
                .filter(|r| r["id"] != *owner)
                .cloned()
                .collect::<Vec<_>>();
            let targets = pool::targets(&self.conn, *owner)?;
            let target = if position == "first" {
                targets.first()
            } else {
                targets.last()
            };
            let result = target
                .cloned()
                .ok_or_else(|| "missing local TOC".into())
                .and_then(|row| task(&self.conn, &a, *owner, row, &choices, true));
            match result {
                Ok(t) => tasks.push(t),
                Err(error) => skipped.push(json!({"project_id":owner,"reason":error.to_string()})),
            }
        }
        if tasks.is_empty() {
            return Err("no eligible chapters for manual advertising".into());
        }
        Ok(AdPlan { tasks, skipped })
    }
    pub fn check_ad_task(&self, task: &AdTask) -> Result<()> {
        check(&self.conn, task)
    }
}
