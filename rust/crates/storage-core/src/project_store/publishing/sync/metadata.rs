//! Missing metadata is not evidence that a known field should be cleared.
use crate::{project_store::base::one, Result};
use rusqlite::{params, Connection};
use serde_json::Value;

fn taxonomy(v: &Value) -> Result<Option<String>> {
    if v.is_null() {
        return Ok(None);
    }
    if !v
        .as_array()
        .is_some_and(|rows| rows.iter().all(Value::is_string))
    {
        return Err("invalid book taxonomy".into());
    }
    // Python json.dumps(...,ensure_ascii=False) uses comma-space separators.
    let rows = v
        .as_array()
        .expect("checked taxonomy")
        .iter()
        .map(serde_json::to_string)
        .collect::<std::result::Result<Vec<_>, _>>()?;
    Ok(Some(format!("[{}]", rows.join(", "))))
}

pub(super) fn apply(conn: &Connection, project: i64, snapshot: &Value) -> Result<()> {
    let cover = snapshot["cover_url"]
        .as_str()
        .ok_or("missing cover field")?;
    let site = snapshot["site_status"]
        .as_str()
        .ok_or("missing site status")?;
    let lifecycle = snapshot["lifecycle_status"].as_str();
    if lifecycle.is_some_and(|v| !matches!(v, "active" | "completed" | "archive")) {
        return Err("invalid lifecycle".into());
    }
    let bookmarks = if snapshot["bookmark_count"].is_null() {
        None
    } else {
        Some(
            snapshot["bookmark_count"]
                .as_i64()
                .filter(|n| *n >= 0)
                .ok_or("invalid bookmark count")?,
        )
    };
    let genres = taxonomy(&snapshot["genres"])?;
    let tags = taxonomy(&snapshot["tags"])?;
    let old = one(conn, "SELECT cover_url FROM projects WHERE id=?", [project])?;
    if !cover.is_empty() && old["cover_url"] != cover {
        conn.execute("UPDATE chapter_ads SET needs_regen=1,updated_at=CURRENT_TIMESTAMP
            WHERE id IN (SELECT chapter_ad_id FROM chapter_ad_projects WHERE advertised_project_id=?)",[project])?;
    }
    conn.execute("UPDATE projects SET cover_url=CASE WHEN ?1<>'' THEN ?1 ELSE cover_url END,
        rulate_site_status=CASE WHEN ?2<>'' THEN ?2 ELSE rulate_site_status END,
        lifecycle_status=COALESCE(?3,lifecycle_status),
        rulate_bookmark_count=COALESCE(?4,rulate_bookmark_count),
        rulate_bookmark_checked_at=CASE WHEN ?4 IS NOT NULL THEN CURRENT_TIMESTAMP ELSE rulate_bookmark_checked_at END,
        rulate_genres_json=COALESCE(?5,rulate_genres_json),
        rulate_genres_seen=CASE WHEN ?5 IS NOT NULL THEN 1 ELSE rulate_genres_seen END,
        rulate_tags_json=COALESCE(?6,rulate_tags_json),
        rulate_tags_seen=CASE WHEN ?6 IS NOT NULL THEN 1 ELSE rulate_tags_seen END,
        rulate_metadata_checked_at=CASE WHEN ?5 IS NOT NULL OR ?6 IS NOT NULL THEN CURRENT_TIMESTAMP ELSE rulate_metadata_checked_at END,
        updated_at=CURRENT_TIMESTAMP WHERE id=?7",params![cover,site,lifecycle,bookmarks,genres,tags,project])?;
    Ok(())
}
