//! Original account-local eligibility and ordered chapter target queries.
use crate::{
    project_store::base::{one, query, ProjectStore},
    Result,
};
use fuul_source_core::advertising::pool_reason;
use rusqlite::{params, Connection};
use serde_json::Value;

pub(super) fn account(conn: &Connection, id: i64) -> Result<Value> {
    let row=one(conn,"SELECT id,site_user_id,ads_pool_mode,ads_new_min_book_id,ads_settings_revision FROM rulate_accounts WHERE id=?",[id])?;
    if id <= 0 || row.is_null() {
        return Err("Rulate account not found".into());
    }
    Ok(row)
}

pub(super) fn projects(conn: &Connection, account: i64) -> Result<Vec<Value>> {
    query(conn,"SELECT p.id,p.account_id,p.rulate_book_id,p.rulate_url,p.title_ru,p.cover_url,
        p.ads_excluded,p.ad_title,p.ads_is_new,p.ads_new_excluded,a.ads_pool_mode,a.ads_new_min_book_id,
        a.ads_settings_revision FROM projects p JOIN rulate_accounts a ON a.id=p.account_id
        WHERE p.account_id=? ORDER BY p.id ASC",[account])
}

pub(super) fn candidates(rows: &[Value], owner: i64, manual: bool) -> Vec<Value> {
    rows.iter()
        .filter(|row| {
            row["id"] != owner
                && pool_reason(
                    row,
                    if manual {
                        "all"
                    } else {
                        row["ads_pool_mode"].as_str().unwrap_or("")
                    },
                    row["ads_new_min_book_id"].as_i64().unwrap_or(0),
                    true,
                )
                .is_empty()
        })
        .cloned()
        .collect()
}

pub(super) fn targets(conn: &Connection, project: i64) -> Result<Vec<Value>> {
    query(conn,"SELECT r.rulate_chapter_id,r.toc_order,r.chapter_number,r.chapter_title,r.chapter_url,
        r.is_paid,r.is_delayed,COALESCE(a.needs_regen,0) AS needs_regen,p.rulate_book_id
        FROM rulate_chapters r JOIN projects p ON p.id=r.project_id
        LEFT JOIN chapter_ads a ON a.owner_project_id=r.project_id AND a.rulate_chapter_id=r.rulate_chapter_id
        WHERE r.project_id=? AND r.rulate_chapter_id>0 ORDER BY r.toc_order,r.rulate_chapter_id",[project])
}

impl ProjectStore {
    pub fn account_ad_settings(&self, id: i64) -> Result<Value> {
        let row = account(&self.conn, id)?;
        Ok(
            serde_json::json!({"ads_pool_mode":row["ads_pool_mode"],"ads_new_min_book_id":row["ads_new_min_book_id"]}),
        )
    }
    pub fn account_ad_pool(&self, id: i64) -> Result<Vec<Value>> {
        account(&self.conn, id)?;
        projects(&self.conn, id)
    }
    pub fn ad_candidates(&self, id: i64, owner: i64) -> Result<Vec<Value>> {
        if owner > 0 {
            let row = one(
                &self.conn,
                "SELECT account_id FROM projects WHERE id=?",
                [owner],
            )?;
            if row["account_id"] != id {
                return Ok(Vec::new());
            }
        }
        Ok(candidates(&projects(&self.conn, id)?, owner, false))
    }
    pub fn ad_targets(&self, project: i64, mode: &str, ids: &[i64]) -> Result<Vec<Value>> {
        let mode = match mode {
            "all" | "free" | "selected" => mode,
            _ => "regen",
        };
        Ok(targets(&self.conn, project)?
            .into_iter()
            .filter(|r| match mode {
                "all" => true,
                "free" => r["is_paid"] == 0,
                "selected" => r["rulate_chapter_id"]
                    .as_i64()
                    .is_some_and(|id| ids.contains(&id)),
                _ => r["needs_regen"] != 0,
            })
            .map(|mut row| {
                if row["chapter_url"].as_str().unwrap_or("").trim().is_empty() {
                    row["chapter_url"] = Value::String(format!(
                        "https://tl.rulate.ru/book/{}/{}",
                        row["rulate_book_id"], row["rulate_chapter_id"]
                    ));
                }
                row
            })
            .collect())
    }

    pub fn ad_counts(&self, project: i64) -> Result<Value> {
        one(&self.conn,"SELECT
            (SELECT COUNT(*) FROM chapter_ad_projects WHERE advertised_project_id=?1) AS usage_count,
            (SELECT COUNT(*) FROM chapter_ads WHERE owner_project_id=?1) AS mapped_chapters,
            (SELECT COUNT(*) FROM chapter_ads WHERE owner_project_id=?1 AND needs_regen<>0) AS pending_regen",
            params![project])
    }
}
