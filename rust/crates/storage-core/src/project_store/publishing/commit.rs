//! One transaction for a verified publication: source, TOC, source link and summary.
use super::{
    plan::{current, PublicationItem, PublicationTarget, PENDING},
    state::{publishing, unique_remote},
};
use crate::{
    project_store::base::{changed, query, ProjectStore},
    Result,
};
use regex::Regex;
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::Value;
use std::sync::OnceLock;

fn number(title: &str) -> Option<i64> {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)(?:глава|chapter)\s*№?\s*(\d+)").unwrap())
        .captures(title)
        .and_then(|c| c[1].parse().ok())
        .filter(|n| *n > 0)
}

fn write_toc(
    conn: &Connection,
    target: &PublicationTarget,
    item: &PublicationItem,
    id: i64,
) -> Result<()> {
    let order: i64 = conn.query_row(
        "SELECT COALESCE((SELECT MAX(toc_order,1) FROM rulate_chapters WHERE project_id=?1 AND rulate_chapter_id=?2),
         (SELECT COALESCE(MAX(toc_order),0)+1 FROM rulate_chapters WHERE project_id=?1))",
        params![target.project,id], |r|r.get(0))?;
    let base = target.book_url.trim_end_matches('/');
    let url = if base.is_empty() {
        format!("https://tl.rulate.ru/book/{}/{id}", target.book)
    } else {
        format!("{base}/{id}")
    };
    conn.execute(
        "INSERT INTO rulate_chapters(project_id,toc_order,rulate_chapter_id,chapter_number,chapter_title,chapter_url,
            is_paid,is_delayed,chapter_status,chapter_html,text_len,sync_status,last_error,fetched_at)
         VALUES(?,?,?,?,?,?,?,?,'3',?,?,'synced','',CURRENT_TIMESTAMP)
         ON CONFLICT(project_id,rulate_chapter_id) DO UPDATE SET toc_order=excluded.toc_order,
         chapter_number=excluded.chapter_number,chapter_title=excluded.chapter_title,chapter_url=excluded.chapter_url,
         is_paid=excluded.is_paid,is_delayed=excluded.is_delayed,chapter_status='3',
         chapter_html=excluded.chapter_html,text_len=excluded.text_len,sync_status='synced',last_error='',
         fetched_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP",
        params![target.project,order.max(1),id,number(&item.title),item.title,url,
            i64::from(item.paid),i64::from(item.delayed),item.html,item.html.chars().count() as i64])?;
    Ok(())
}

pub(super) fn refresh(conn: &Connection, project: i64) -> Result<()> {
    conn.execute("UPDATE projects SET rulate_chapter_count=(SELECT COUNT(*) FROM rulate_chapters WHERE project_id=?1),
         updated_at=CURRENT_TIMESTAMP WHERE id=?1",[project])?;
    conn.execute(
        "INSERT INTO project_runtime_summary(project_id,delayed_until,delayed_chapter_count,
         rulate_local_total_count,rulate_synced_chapter_count,summary_version,updated_at)
         SELECT ?1,
         COALESCE(MAX(CASE WHEN is_delayed=1 AND toc_order>bounds.last_non_delayed AND scheduled_at<>'' THEN scheduled_at END),''),
         COALESCE(SUM(CASE WHEN is_delayed=1 AND toc_order>bounds.last_non_delayed THEN 1 ELSE 0 END),0),
         COUNT(rc.id),COALESCE(SUM(CASE WHEN sync_status='synced' AND text_len>0 THEN 1 ELSE 0 END),0),2,CURRENT_TIMESTAMP
         FROM rulate_chapters rc CROSS JOIN
         (SELECT COALESCE(MAX(CASE WHEN is_delayed=0 THEN toc_order END),0) AS last_non_delayed FROM rulate_chapters WHERE project_id=?1) bounds
         WHERE rc.project_id=?1
         ON CONFLICT(project_id) DO UPDATE SET delayed_until=excluded.delayed_until,
         delayed_chapter_count=excluded.delayed_chapter_count,rulate_local_total_count=excluded.rulate_local_total_count,
         rulate_synced_chapter_count=excluded.rulate_synced_chapter_count,summary_version=2,updated_at=CURRENT_TIMESTAMP",
        [project])?;
    Ok(())
}

impl ProjectStore {
    /// Called only after the browser verifies the same book/chapter and text.
    pub fn record_verified_publication(
        &mut self,
        target: &PublicationTarget,
        item: &PublicationItem,
        id: i64,
    ) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let row = current(&tx, target, item)?;
        publishing(&row)?;
        unique_remote(&tx, target, item, id)?;
        if row["rulate_chapter_id"].as_i64() != Some(id) || row["publish_error"] != PENDING {
            return Err("verified publication has no retained remote identity".into());
        }
        changed(tx.execute("UPDATE source_chapters SET publish_status='published',publish_error='',rulate_chapter_id=?,
            published_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE project_source_id=? AND chapter_index=?",
            params![id,target.source,item.index])?,"publication source update failed")?;
        write_toc(&tx, target, item, id)?;
        tx.execute("INSERT OR IGNORE INTO source_rulate_links(project_id,project_source_id,source_chapter_index,rulate_chapter_id) VALUES(?,?,?,?)",
            params![target.project,target.source,item.index,id])?;
        refresh(&tx, target.project)?;
        tx.commit()?;
        Ok(())
    }

    pub fn published_toc(&self, project: i64) -> Result<Vec<Value>> {
        query(
            &self.conn,
            "SELECT * FROM rulate_chapters WHERE project_id=? ORDER BY toc_order,rulate_chapter_id",
            [project],
        )
    }
}
