use super::super::super::base::{one, query};
use crate::Result;
use fuul_source_core::advertising::{flag, pool_reason};
use rusqlite::{params, Connection};
use serde_json::{json, Value};

const PROJECT: &str = "
    SELECT p.account_id,p.rulate_book_id,p.title_ru,p.cover_url,p.ads_excluded,
           p.ad_title,p.ads_is_new,p.ads_new_excluded,a.ads_pool_mode,a.ads_new_min_book_id
    FROM projects p LEFT JOIN rulate_accounts a ON a.id=p.account_id
    WHERE p.id=?1 AND p.account_id=?2";
const USAGES: &str = "
    SELECT owner.id AS owner_project_id,owner.title_ru AS owner_title,
           owner.rulate_book_id AS owner_rulate_book_id,
           owner.rulate_url AS owner_rulate_url,owner.account_id AS owner_account_id,
           COUNT(DISTINCT ads.id) AS chapter_count,
           SUM(CASE WHEN COALESCE(ads.needs_regen,0)<>0 THEN 1 ELSE 0 END) AS pending_regen,
           MAX(COALESCE(ads.updated_at,'')) AS last_updated,
           GROUP_CONCAT(ads.rulate_chapter_id,',') AS chapter_ids
    FROM chapter_ad_projects mapping
    JOIN chapter_ads ads ON ads.id=mapping.chapter_ad_id
    JOIN projects owner ON owner.id=ads.owner_project_id
    WHERE mapping.advertised_project_id=?1 AND owner.account_id=?2
    GROUP BY owner.id,owner.title_ru,owner.rulate_book_id,owner.rulate_url,owner.account_id
    ORDER BY chapter_count DESC,owner.title_ru COLLATE NOCASE ASC,owner.id ASC";

fn usages(conn: &Connection, account: i64, project: i64) -> Result<Vec<Value>> {
    let mut rows = query(conn, USAGES, params![project, account])?;
    for row in &mut rows {
        let mut ids = row["chapter_ids"]
            .as_str()
            .unwrap_or("")
            .split(',')
            .filter_map(|s| s.parse::<i64>().ok())
            .filter(|&n| n > 0)
            .collect::<Vec<_>>();
        ids.sort_unstable();
        ids.dedup();
        row["chapter_ids"] = json!(ids);
    }
    Ok(rows)
}

pub(super) fn summary(conn: &Connection, account: i64, project: i64) -> Result<Value> {
    let row = one(conn, PROJECT, params![project, account])?;
    if row.is_null() {
        return Err("project outside account scope".into());
    }
    let own = one(
        conn,
        "SELECT COUNT(*) AS mapped_chapters,
                COALESCE(SUM(CASE WHEN needs_regen<>0 THEN 1 ELSE 0 END),0) AS pending_regen
         FROM chapter_ads WHERE owner_project_id=?",
        [project],
    )?;
    let usage = usages(conn, account, project)?;
    let usage_count = usage
        .iter()
        .map(|r| r["chapter_count"].as_i64().unwrap_or(0))
        .sum::<i64>();
    let mode = row["ads_pool_mode"]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or("all");
    let minimum = row["ads_new_min_book_id"].as_i64().unwrap_or(0);
    Ok(json!({
        "project_id": project, "account_id": account,
        "rulate_book_id": row["rulate_book_id"],
        "ads_excluded": flag(&row["ads_excluded"]),
        "has_cover": !row["cover_url"].as_str().unwrap_or("").trim().is_empty(),
        "usage_count": usage_count, "usage_projects": usage,
        "mapped_chapters": own["mapped_chapters"], "pending_regen": own["pending_regen"],
        "ad_title": row["ad_title"].as_str().unwrap_or(""),
        "ads_is_new": flag(&row["ads_is_new"]),
        "ads_new_excluded": flag(&row["ads_new_excluded"]),
        "ads_pool_mode": mode, "ads_new_min_book_id": minimum,
        "pool_reason": pool_reason(&row, mode, minimum, true)
    }))
}
