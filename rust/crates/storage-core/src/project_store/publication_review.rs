//! Read-only publication review and same-selection admission. A review hash
//! detects changes; it is not authentication or authority to submit.
use super::{
    advertising::AdOptions,
    base::{one, query, ProjectStore},
    publishing::{ChapterSelection, PublicationPlan},
};
use crate::{open_read_only, Result};
use fuul_source_core::chapter_context::sha;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::Path;

const MAX_SELECTED: usize = 256;
const MAX_BODY_BYTES: usize = 2 * 1024 * 1024;
const MAX_TOTAL_BYTES: usize = 32 * 1024 * 1024;

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct RulateReviewRequest {
    pub account: i64,
    pub project: i64,
    pub source: i64,
    pub chapters: Vec<ChapterSelection>,
    pub allow_gaps: bool,
    pub delay_seconds: f64,
    pub spread_seconds: f64,
    #[serde(default)]
    pub ads: AdOptions,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct BoostyReviewRequest {
    pub account: i64,
    pub project: i64,
    pub posts: Vec<i64>,
}

#[derive(Deserialize, Serialize)]
#[serde(tag = "site", content = "request", rename_all = "snake_case")]
pub enum ReviewRequest {
    Rulate(RulateReviewRequest),
    Boosty(BoostyReviewRequest),
}

#[derive(Serialize)]
pub struct PublicationReview {
    pub fingerprint: String,
    pub ready: bool,
    pub summary: Value,
}

impl PublicationReview {
    fn new(summary: Value, ready: bool) -> Self {
        let fingerprint = sha(&json!(["FUUL_PUBLICATION_REVIEW_V1", ready, summary]).to_string());
        Self {
            fingerprint,
            ready,
            summary,
        }
    }

    pub fn require(&self, expected: &str) -> Result<()> {
        if !self.ready || expected != self.fingerprint {
            return Err("publication review changed or is not ready; review again".into());
        }
        Ok(())
    }
}

fn count(size: usize) -> Result<()> {
    if size == 0 || size > MAX_SELECTED {
        return Err("invalid or oversized publication selection".into());
    }
    Ok(())
}

fn add_bytes(total: &mut usize, bytes: usize) -> Result<()> {
    *total = total
        .checked_add(bytes)
        .ok_or("publication size overflow")?;
    if bytes > MAX_BODY_BYTES || *total > MAX_TOTAL_BYTES {
        return Err("publication body exceeds review budget".into());
    }
    Ok(())
}

impl ProjectStore {
    pub fn review_rulate(
        &self,
        request: &RulateReviewRequest,
    ) -> Result<(PublicationPlan, PublicationReview)> {
        count(request.chapters.len())?;
        if request.account <= 0
            || [request.delay_seconds, request.spread_seconds]
                .iter()
                .any(|v| !v.is_finite() || *v < 0.0)
        {
            return Err("invalid publication account or timing".into());
        }
        let plan = self.plan_publication(request.project, request.source, &request.chapters)?;
        if plan.target.account != request.account {
            return Err("Rulate publication outside selected account".into());
        }
        let mut bytes = 0;
        for item in &plan.items {
            add_bytes(&mut bytes, item.html.len())?;
        }
        let ready = !plan.items.is_empty()
            && plan.skipped.is_empty()
            && (plan.gaps.is_empty() || request.allow_gaps);
        let ads = self.review_publication_ads(request.account, request.project, request.ads)?;
        let review = PublicationReview::new(
            json!({
                "site":"rulate","account":request.account,"project":request.project,
                "source":request.source,"site_user":plan.target.site_user,
                "book":plan.target.book,"book_url":plan.target.book_url,
                "allow_gaps":request.allow_gaps,"delay_seconds":request.delay_seconds,
                "spread_seconds":request.spread_seconds,"ads":ads,
                "items":plan.review_items(),"skipped":plan.skipped,"gaps":plan.gaps
            }),
            ready,
        );
        Ok((plan, review))
    }

    pub fn review_boosty(
        &self,
        request: &BoostyReviewRequest,
        now: &str,
    ) -> Result<PublicationReview> {
        count(request.posts.len())?;
        let ids =
            self.select_boosty_queue_at(request.project, request.account, &request.posts, now)?;
        let account = self.boosty_account(request.account)?;
        let creator = account["creator_slug"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("missing Boosty creator")?;
        let mut total = 0;
        let mut items = Vec::with_capacity(ids.len());
        for id in ids {
            let post = self.boosty_post(id)?;
            let body = post["body_text"]
                .as_str()
                .ok_or("missing Boosty post body")?;
            add_bytes(&mut total, body.len())?;
            if body.trim().is_empty()
                || post["char_count"].as_u64() != Some(body.chars().count() as u64)
            {
                return Err("Boosty post body changed or empty".into());
            }
            items.push(boosty_item(&self.conn, request.account, &post)?);
        }
        Ok(PublicationReview::new(
            json!({
                "site":"boosty","account":request.account,"project":request.project,
                "creator":creator,"items":items
            }),
            true,
        ))
    }
}

fn boosty_item(conn: &rusqlite::Connection, account: i64, post: &Value) -> Result<Value> {
    let level = match post["subscription_level_id"].as_i64() {
        Some(id) => one(
            conn,
            "SELECT id,name,price_text,remote_key,active FROM boosty_subscription_levels
             WHERE id=?1 AND account_id=?2",
            rusqlite::params![id, account],
        )?,
        None => Value::Null,
    };
    Ok(json!({
        "id":post["id"],"source":post["project_source_id"],"part":post["part_number"],
        "title":post["title"],"first":post["first_chapter_index"],"last":post["last_chapter_index"],
        "scheduled_at":post["scheduled_at"],"access_mode":post["access_mode"],
        "subscription_level_id":post["subscription_level_id"],"level_name":level["name"],
        "level_price":level["price_text"],"level_revision":sha(&level.to_string()),
        "body_chars":post["char_count"],"post_revision":sha(&post.to_string())
    }))
}

/// Query-only consistent snapshot. This operation never launches a browser,
/// claims a task, modifies a translation or records a remote receipt.
pub fn preview(db: &Path, request: &ReviewRequest, now: &str) -> Result<PublicationReview> {
    let store = ProjectStore {
        conn: open_read_only(db)?,
    };
    let tx = store.conn.unchecked_transaction()?;
    // The existing methods need the owning connection. This handle borrows
    // the same connection while the transaction is active.
    let result = match request {
        ReviewRequest::Rulate(request) => store.review_rulate(request)?.1,
        ReviewRequest::Boosty(request) => store.review_boosty(request, now)?,
    };
    tx.commit()?;
    Ok(result)
}

/// Bounded headers for the selected project, never browser profile paths or bodies.
pub fn boosty_catalog(db: &Path, owner: i64, project: i64) -> Result<Vec<Value>> {
    let conn = open_read_only(db)?;
    let rows = query(
        &conn,
        "SELECT p.id,p.account_id,a.creator_slug,p.title,p.part_number,p.scheduled_at,
         p.access_mode,p.status,p.char_count FROM boosty_posts p
         JOIN projects b ON b.id=p.project_id JOIN boosty_accounts a ON a.id=p.account_id
         WHERE b.id=? AND b.account_id=? AND p.remote_url='' AND p.status='ready'
         ORDER BY p.account_id,p.scheduled_at,p.part_number,p.id LIMIT 257",
        rusqlite::params![project, owner],
    )?;
    if rows.len() > MAX_SELECTED {
        return Err("select a smaller Boosty queue".into());
    }
    Ok(rows)
}
