use super::super::super::base::{one, query};
use crate::Result;
use rusqlite::Connection;
use serde_json::{json, Value};

const STATS: &str = "
    SELECT
        COALESCE(SUM(CASE WHEN stat_date=date('now','localtime') THEN income ELSE 0 END),0) AS income_today,
        COALESCE(SUM(CASE WHEN stat_date>=date('now','localtime','-6 day') THEN income ELSE 0 END),0) AS income_7d,
        COALESCE(SUM(CASE WHEN stat_date>=date('now','localtime','-29 day') THEN income ELSE 0 END),0) AS income_30d,
        COALESCE(SUM(income),0) AS income_all,
        COALESCE(SUM(CASE WHEN stat_date>=date('now','localtime','-29 day') THEN views ELSE 0 END),0) AS views_30d,
        COALESCE(SUM(CASE WHEN stat_date>=date('now','localtime','-29 day') THEN purchases ELSE 0 END),0) AS purchases_30d,
        COALESCE(SUM(CASE WHEN stat_date>=date('now','localtime','-29 day') THEN subscriptions ELSE 0 END),0) AS subscriptions_30d,
        COALESCE(MAX(stat_date),'') AS last_stat_date,COUNT(*) AS stat_days
    FROM rulate_daily_stats WHERE project_id=?";

const API: &str = "
    SELECT COALESCE(SUM(provider_requests),0) AS api_requests,
           COALESCE(SUM(total_tokens),0) AS api_total_tokens,
           COALESCE(SUM(input_tokens),0) AS api_input_tokens,
           COALESCE(SUM(output_tokens),0) AS api_output_tokens
    FROM project_api_usage WHERE project_id=?";

const PUBLICATION: &str = "
    WITH bounds AS (
        SELECT COALESCE(MAX(CASE WHEN is_delayed=0 THEN toc_order END),0) AS last_non_delayed_order
        FROM rulate_chapters WHERE project_id=?1
    )
    SELECT COUNT(*) AS rulate_chapters,
           COALESCE(SUM(CASE WHEN is_delayed=1 AND toc_order>bounds.last_non_delayed_order
                            THEN 1 ELSE 0 END),0) AS delayed_chapters,
           COALESCE(MAX(CASE WHEN is_delayed=1 AND toc_order>bounds.last_non_delayed_order
                            AND scheduled_at<>'' THEN scheduled_at END),'') AS delayed_until
    FROM rulate_chapters,bounds WHERE project_id=?1";

const SYNC: &str = "
    SELECT last_synced_at,last_error FROM rulate_stats_sync_state WHERE project_id=?";

const DAILY: &str = "
    SELECT stat_date,views,likes,thanks,bookmarks,income,author_support,
           purchases,subscriptions,audio,synced_at
    FROM rulate_daily_stats WHERE project_id=? ORDER BY stat_date DESC LIMIT 20000";

fn summary(conn: &Connection, project: i64) -> Result<Value> {
    let mut result = one(conn, STATS, [project])?;
    let out = result.as_object_mut().ok_or("invalid statistics summary")?;
    for sql in [API, PUBLICATION] {
        let row = one(conn, sql, [project])?;
        out.extend(row.as_object().ok_or("invalid aggregate")?.clone());
    }
    let state = one(conn, SYNC, [project])?;
    for key in ["last_synced_at", "last_error"] {
        out.insert(key.to_owned(), json!(state[key].as_str().unwrap_or("")));
    }
    Ok(result)
}

fn bookmarks(daily: &[Value]) -> Result<Vec<Value>> {
    let mut total = 0i64;
    let mut points = Vec::new();
    for row in daily.iter().rev() {
        let date = row["stat_date"].as_str().unwrap_or("");
        if date.trim().is_empty() {
            continue;
        }
        let increment = row["bookmarks"].as_i64().unwrap_or(0).max(0);
        total = total
            .checked_add(increment)
            .ok_or("bookmark counter overflow")?;
        points.push(json!({
            "stat_date": date, "bookmarks_new": increment,
            "bookmarks_total": total, "series": "Всего закладок", "value": total as f64
        }));
    }
    Ok(points)
}

pub(super) fn snapshot(conn: &Connection, project: i64) -> Result<Value> {
    let summary = summary(conn, project)?;
    let daily = query(conn, DAILY, [project])?;
    let bookmarks = bookmarks(&daily)?;
    Ok(json!({"summary":summary,"daily":daily,"bookmarks":bookmarks}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cumulative_bookmarks_use_ascending_dates_and_ignore_negative_deltas() {
        let rows = vec![
            json!({"stat_date":"2030-01-03","bookmarks":5}),
            json!({"stat_date":"2030-01-02","bookmarks":-1}),
            json!({"stat_date":"2030-01-01","bookmarks":2}),
        ];
        let result = bookmarks(&rows).unwrap();
        assert_eq!(result[0]["bookmarks_total"], 2);
        assert_eq!(result[1]["bookmarks_new"], 0);
        assert_eq!(result[2]["bookmarks_total"], 7);
    }
}
