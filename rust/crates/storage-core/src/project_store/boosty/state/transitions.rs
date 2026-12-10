//! Recovery and explicitly reviewed retry, independent of browser code.
use crate::{
    project_store::base::{changed, query, ProjectStore},
    Result,
};
use rusqlite::{params, Connection, TransactionBehavior};

pub(super) fn finish(
    conn: &Connection,
    id: i64,
    status: &str,
    error: &str,
    url: &str,
    method: &str,
    retry: i64,
) -> Result<()> {
    changed(
        conn.execute(
            "UPDATE boosty_posts SET status=?1,last_error=?2,
        remote_url=CASE WHEN ?3<>'' THEN ?3 ELSE remote_url END,retry_count=retry_count+?4,
        published_at=CASE WHEN ?1='published' THEN CURRENT_TIMESTAMP ELSE published_at END,
        confirmation_method=CASE WHEN ?5<>'' THEN ?5 ELSE confirmation_method END,
        confirmed_at=CASE WHEN ?5<>'' THEN CURRENT_TIMESTAMP ELSE confirmed_at END,
        updated_at=CURRENT_TIMESTAMP WHERE id=?6",
            params![status, error, url, retry, method, id],
        )?,
        "unknown Boosty post",
    )?;
    conn.execute("INSERT INTO boosty_publish_events(boosty_post_id,event,details,remote_url) VALUES(?,?,?,?)",
        params![id,status,error,url])?;
    Ok(())
}
impl ProjectStore {
    /// Run once at exclusive application startup, not while workers are active.
    pub fn recover_boosty_uploads(&mut self) -> Result<usize> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let rows = query(
            &tx,
            "SELECT id FROM boosty_posts WHERE status='uploading'",
            [],
        )?;
        for row in &rows {
            let id = row["id"].as_i64().ok_or("invalid post ID")?;
            changed(tx.execute("UPDATE boosty_posts SET status='uncertain',
                last_error='Программа завершилась во время отправки; проверьте Boosty перед повтором',
                updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='uploading'",[id])?,"upload recovery lost")?;
            tx.execute(
                "INSERT INTO boosty_publish_events(boosty_post_id,event,details)
                VALUES(?,'recovered_uncertain','interrupted')",
                [id],
            )?;
        }
        tx.commit()?;
        Ok(rows.len())
    }
    pub fn retry_boosty_after_review(&mut self, id: i64, confirmed_absent: bool) -> Result<()> {
        if !confirmed_absent {
            return Err("explicit remote absence confirmation required".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        changed(tx.execute("UPDATE boosty_posts SET status='ready',last_error='',confirmation_method='',
            confirmed_at='',updated_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('failed','uncertain') AND remote_url=''",
            [id])?,"post is not eligible for reviewed retry")?;
        tx.execute(
            "INSERT INTO boosty_publish_events(boosty_post_id,event,details)
            VALUES(?,'manual_retry_after_review','user-confirmed-not-on-boosty')",
            [id],
        )?;
        tx.commit()?;
        Ok(())
    }
}
