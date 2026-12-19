//! M08 main-table projection using an independent query-only SQLite handle.
use super::base::query;
use crate::{open_read_only, Result};
use serde_json::Value;
use std::path::Path;

const PROJECTS: &str = r#"
WITH scoped_projects AS (
    SELECT id, rulate_book_id, rulate_url, title_ru, rulate_chapter_count,
           stage, status, lifecycle_status, rulate_site_status, last_error,
           created_at, updated_at, account_id, cover_url, rulate_registered_at, ads_excluded,
           ad_title, ads_is_new, ads_new_excluded,
           rulate_bookmark_count, rulate_bookmark_checked_at, is_pinned
    FROM projects
    WHERE account_id = ?1
),
ranked_sources AS (
    SELECT
        ps.project_id, ps.id AS project_source_id, ps.toc_count, ps.source_url, ps.domain,
        ROW_NUMBER() OVER (
            PARTITION BY ps.project_id
            ORDER BY ps.toc_count DESC, ps.is_primary DESC, ps.id ASC
        ) AS rn
    FROM project_sources ps
    JOIN scoped_projects sp ON sp.id = ps.project_id
)
SELECT
    p.id, p.rulate_book_id, p.rulate_url, p.title_ru, p.rulate_chapter_count,
    p.stage, p.status, p.lifecycle_status, p.rulate_site_status, p.last_error,
    p.created_at, p.updated_at, p.account_id, p.cover_url, p.rulate_registered_at, p.ads_excluded,
    p.ad_title, p.ads_is_new, p.ads_new_excluded,
    p.rulate_bookmark_count, p.rulate_bookmark_checked_at, p.is_pinned,
    COALESCE(a.login, '') AS account_login,
    COALESCE(a.site_user_id, 0) AS account_site_user_id,
    COALESCE(prs.rulate_local_total_count, 0) AS rulate_local_total_count,
    COALESCE(prs.rulate_synced_chapter_count, 0) AS rulate_synced_chapter_count,
    COALESCE(ps.toc_count, 0) AS source_chapter_count,
    COALESCE((
        SELECT COUNT(*)
        FROM source_chapters sc
        WHERE sc.project_source_id = ps.project_source_id
          AND sc.chapter_index BETWEEN 1 AND ps.toc_count
          AND sc.translation_status IN ('translated', 'edited')
          AND sc.translated_text_len > 0
    ), 0) AS translated_chapter_count,
    COALESCE(NULLIF(d.source_url, ''), NULLIF(ps.source_url, ''), '') AS source_url_display,
    COALESCE(NULLIF(d.source_domain, ''), NULLIF(ps.domain, ''), '') AS source_domain_display,
    COALESCE(d.scan_status, '') AS source_discovery_status,
    COALESCE(prs.delayed_until, '') AS delayed_until,
    COALESCE(prs.delayed_chapter_count, 0) AS delayed_chapter_count
FROM scoped_projects p
LEFT JOIN rulate_accounts a ON a.id = p.account_id
LEFT JOIN ranked_sources ps ON ps.project_id = p.id AND ps.rn = 1
LEFT JOIN rulate_source_discovery d ON d.project_id = p.id
LEFT JOIN project_runtime_summary prs ON prs.project_id = p.id
ORDER BY p.id ASC
"#;

/// Only display metadata, not passwords, cookies or profile settings.
pub fn accounts(db: &Path) -> Result<Vec<Value>> {
    let conn = open_read_only(db)?;
    query(
        &conn,
        "SELECT a.id,a.login,a.site_user_id,a.auth_status,a.last_auth,COUNT(p.id) AS project_count
         FROM rulate_accounts a LEFT JOIN projects p ON p.account_id=a.id
         GROUP BY a.id ORDER BY a.login COLLATE NOCASE,a.id",
        [],
    )
}

/// The legacy group is shown only when unassigned projects exist.
pub fn unassigned_project_count(db: &Path) -> Result<i64> {
    let conn = open_read_only(db)?;
    Ok(conn.query_row(
        "SELECT COUNT(*) FROM projects WHERE account_id=0",
        [],
        |row| row.get(0),
    )?)
}

/// Zero is the original unassigned/legacy scope, not "all accounts".
/// A negative/no selection belongs to the view, never to this SQL query.
/// The original translator-team hover enrichment is a separate operation.
pub fn account_projects(db: &Path, account: i64) -> Result<Vec<Value>> {
    if account < 0 {
        return Err("select a valid Rulate account".into());
    }
    let conn = open_read_only(db)?;
    query(&conn, PROJECTS, [account])
}

pub mod account_reports;
pub mod card;
pub mod chapter_view;
pub mod metrics;
pub mod quality_view;

#[cfg(test)]
mod tests;
