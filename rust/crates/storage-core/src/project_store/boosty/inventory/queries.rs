//! Fixed metadata query shapes.
use crate::{project_store::base::query, Result};
use rusqlite::Connection;
use serde_json::Value;

pub(super) fn ready(conn: &Connection, project: Option<i64>) -> Result<Vec<Value>> {
    query(
        conn,
        "SELECT ps.project_id,sc.chapter_index FROM source_chapters sc
        JOIN project_sources ps ON ps.id=sc.project_source_id
        WHERE (?1 IS NULL OR ps.project_id=?1)
            AND sc.translation_status IN ('translated','edited') AND sc.translated_text_len>0
        UNION SELECT project_id,COALESCE(NULLIF(chapter_number,0),toc_order) FROM rulate_chapters
        WHERE (?1 IS NULL OR project_id=?1) AND text_len>0 AND TRIM(chapter_html)<>''",
        [project],
    )
}

pub(super) fn local(conn: &Connection, project: Option<i64>) -> Result<Vec<Value>> {
    query(
        conn,
        "SELECT p.project_id,pc.chapter_index,p.status,p.confirmation_method,p.remote_url,
        COALESCE(a.creator_slug,'') AS creator_slug FROM boosty_posts p
        JOIN boosty_post_chapters pc ON pc.boosty_post_id=p.id
        LEFT JOIN boosty_accounts a ON a.id=p.account_id
        WHERE (?1 IS NULL OR p.project_id=?1)",
        [project],
    )
}

pub(super) fn external(conn: &Connection, project: Option<i64>) -> Result<Vec<Value>> {
    query(
        conn,
        "SELECT project_id,first_chapter_index,last_chapter_index,confirmation_status,
        publication_state,creator_slug,remote_url FROM boosty_external_posts
        WHERE (?1 IS NULL OR project_id=?1)",
        [project],
    )
}

pub(super) fn summaries(conn: &Connection, account: Option<i64>) -> Result<Vec<Value>> {
    query(
        conn,
        "SELECT p.id AS project_id, p.title_ru AS title, p.rulate_book_id,
        p.rulate_chapter_count, p.account_id AS rulate_account_id,
        p.lifecycle_status, p.stage, p.status,
        COALESCE(a.login,'Без аккаунта') AS rulate_account,
        COALESCE(bp.post_total,0)+COALESCE(ep.post_total,0) AS post_total,
        COALESCE(bp.ready_parts,0) AS ready_parts,
        COALESCE(bp.published_parts,0)+COALESCE(ep.published_parts,0) AS published_parts,
        COALESCE(bp.scheduled_parts,0)+COALESCE(ep.scheduled_parts,0) AS scheduled_parts,
        COALESCE(bp.review_parts,0)+COALESCE(ep.review_parts,0) AS review_parts
        FROM projects p LEFT JOIN rulate_accounts a ON a.id=p.account_id
        LEFT JOIN (
        SELECT project_id, COUNT(*) AS post_total,
        SUM(CASE WHEN status='ready' THEN 1 ELSE 0 END) AS ready_parts,
        SUM(CASE WHEN status='published' AND confirmation_method IN ('browser','manual')
        AND remote_url<>'' THEN 1 ELSE 0 END) AS published_parts,
        SUM(CASE WHEN status='scheduled' AND confirmation_method IN ('browser','manual')
        AND remote_url<>'' THEN 1 ELSE 0 END) AS scheduled_parts,
        SUM(CASE WHEN status IN ('uncertain','uploading','failed') OR
        (status IN ('published','scheduled') AND
        (confirmation_method NOT IN ('browser','manual') OR remote_url=''))
        THEN 1 ELSE 0 END) AS review_parts
        FROM boosty_posts GROUP BY project_id
        ) bp ON bp.project_id=p.id
        LEFT JOIN (
        SELECT project_id, COUNT(*) AS post_total,
        SUM(CASE WHEN confirmation_status='confirmed' AND publication_state='published'
        THEN 1 ELSE 0 END) AS published_parts,
        SUM(CASE WHEN confirmation_status='confirmed' AND publication_state='scheduled'
        THEN 1 ELSE 0 END) AS scheduled_parts,
        SUM(CASE WHEN confirmation_status<>'confirmed' THEN 1 ELSE 0 END) AS review_parts
        FROM boosty_external_posts GROUP BY project_id
        ) ep ON ep.project_id=p.id
         WHERE (?1 IS NULL OR p.account_id=?1) ORDER BY p.title_ru COLLATE NOCASE,p.id",
        [account],
    )
}
