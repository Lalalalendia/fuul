//! Rescue cached chapters before removal; never release an uncertain or active create journal.
use crate::Result;
use rusqlite::{params, Connection};

pub(super) fn rescue(conn: &Connection, project: i64, id: i64) -> Result<()> {
    conn.execute("INSERT INTO rulate_rescued_chapters(project_id,rulate_chapter_id,toc_order,chapter_number,
        chapter_title,chapter_url,is_paid,is_delayed,chapter_html,text_len,sync_status,fetched_at)
        SELECT project_id,rulate_chapter_id,toc_order,chapter_number,chapter_title,chapter_url,is_paid,is_delayed,
        chapter_html,text_len,sync_status,fetched_at FROM rulate_chapters WHERE project_id=?1 AND rulate_chapter_id=?2
        ON CONFLICT(project_id,rulate_chapter_id) DO UPDATE SET toc_order=excluded.toc_order,
        chapter_number=excluded.chapter_number,chapter_title=excluded.chapter_title,chapter_url=excluded.chapter_url,
        is_paid=excluded.is_paid,is_delayed=excluded.is_delayed,
        chapter_html=CASE WHEN LENGTH(TRIM(excluded.chapter_html))>0 THEN excluded.chapter_html ELSE rulate_rescued_chapters.chapter_html END,
        text_len=MAX(rulate_rescued_chapters.text_len,excluded.text_len),
        sync_status=CASE WHEN LENGTH(TRIM(excluded.chapter_html))>0 THEN excluded.sync_status ELSE rulate_rescued_chapters.sync_status END,
        fetched_at=CASE WHEN LENGTH(TRIM(excluded.chapter_html))>0 THEN excluded.fetched_at ELSE rulate_rescued_chapters.fetched_at END,
        rescued_at=CURRENT_TIMESTAMP",params![project,id])?;
    conn.execute(
        "DELETE FROM chapter_ads WHERE owner_project_id=?1 AND rulate_chapter_id=?2",
        params![project, id],
    )?;
    conn.execute(
        "DELETE FROM rulate_chapters WHERE project_id=?1 AND rulate_chapter_id=?2",
        params![project, id],
    )?;
    Ok(())
}

pub(super) fn release(conn: &Connection, project: i64) -> Result<usize> {
    // The publication journal is stronger evidence than an absent row.
    // In particular, never turn an unknown create receipt into a new create.
    let released=conn.execute("UPDATE source_chapters SET publish_status='',publish_error='',rulate_chapter_id=0,
        published_at='',updated_at=CURRENT_TIMESTAMP
        WHERE project_source_id IN (SELECT id FROM project_sources WHERE project_id=?1)
        AND publish_status='published' AND publish_error NOT LIKE 'RULATE_CREATE_UNCERTAIN%'
        AND NOT EXISTS(SELECT 1 FROM rulate_chapters r WHERE r.project_id=?1 AND r.rulate_chapter_id=source_chapters.rulate_chapter_id)
        AND NOT EXISTS(SELECT 1 FROM source_rulate_links l JOIN rulate_chapters r
           ON r.project_id=l.project_id AND r.rulate_chapter_id=l.rulate_chapter_id
           WHERE l.project_id=?1 AND l.project_source_id=source_chapters.project_source_id
           AND l.source_chapter_index=source_chapters.chapter_index)",[project])?;
    conn.execute("DELETE FROM source_rulate_links WHERE project_id=?1 AND NOT EXISTS(
        SELECT 1 FROM rulate_chapters r WHERE r.project_id=?1 AND r.rulate_chapter_id=source_rulate_links.rulate_chapter_id)",[project])?;
    Ok(released)
}
