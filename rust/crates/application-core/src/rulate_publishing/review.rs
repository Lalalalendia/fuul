//! Rebuild the exact selected plan immediately before invoking the runner.
//! The caller owns an exclusive application worker and explicit user consent.
use super::{
    browser::RulatePage,
    runner::{publish, PublishClock, PublishPolicy},
};
use fuul_storage_core::{
    project_store::{publication_review::RulateReviewRequest, ProjectStore},
    Result,
};
use serde_json::Value;

pub fn publish_reviewed(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    request: &RulateReviewRequest,
    expected: &str,
) -> Result<Value> {
    if request.ads.active() {
        return Err("advertisements require the shared publication batch".into());
    }
    let (plan, review) = store.review_rulate(request)?;
    review.require(expected)?;
    publish(
        store,
        page,
        clock,
        &plan,
        PublishPolicy {
            allow_gaps: request.allow_gaps,
            delay_seconds: request.delay_seconds,
            spread_seconds: request.spread_seconds,
        },
    )
}
