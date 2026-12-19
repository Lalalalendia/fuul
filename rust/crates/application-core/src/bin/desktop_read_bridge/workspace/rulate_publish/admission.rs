//! Exact bounded review admission; no browser or network effects.
use fuul_application_core::rulate_publishing::{batch::BatchOptions, PublishPolicy};
use fuul_storage_core::{
    project_store::{
        publication_review::RulateReviewRequest, publishing::PublicationPlan, ProjectStore,
    },
    Result,
};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    pub(super) selection: RulateReviewRequest,
    pub(super) expected: String,
    pub(super) consent: String,
    pub(super) now: String,
}

impl Request {
    pub(super) fn options(&self, store: &ProjectStore) -> Result<BatchOptions> {
        Ok(BatchOptions {
            timing: PublishPolicy {
                allow_gaps: self.selection.allow_gaps,
                delay_seconds: self.selection.delay_seconds,
                spread_seconds: self.selection.spread_seconds,
            },
            ads: store.review_publication_ads(
                self.selection.account,
                self.selection.project,
                self.selection.ads,
            )?,
        })
    }
}

pub(super) fn approve(
    store: &ProjectStore,
    req: &Request,
    owner: i64,
    project: i64,
) -> Result<PublicationPlan> {
    if req.selection.account != owner
        || req.selection.project != project
        || !(1..=32).contains(&req.selection.chapters.len())
        || req.selection.delay_seconds > 3600.0
        || req.selection.spread_seconds > 31_536_000.0
        || (req.selection.spread_seconds > 0.0 && req.selection.delay_seconds != 0.0)
        || req.consent != "PUBLISH_RULATE_BATCH"
    {
        return Err("explicit bounded Rulate batch consent required".into());
    }
    let (plan, review) = store.review_rulate(&req.selection)?;
    review.require(&req.expected)?;
    if plan.items.len() != req.selection.chapters.len() {
        return Err("selection no longer complete".into());
    }
    for item in &plan.items {
        if item.remote_id > 0 {
            let row = store.get_chapter(plan.target.source, item.index)?;
            if !matches!(
                row["publish_status"].as_str(),
                Some("failed" | "stopped" | "publishing")
            ) {
                return Err("only a retained interrupted publication may reuse an ID".into());
            }
        }
    }
    Ok(plan)
}
