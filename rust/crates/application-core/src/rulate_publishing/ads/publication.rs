//! Advertisement placement is a separate step after a durable chapter receipt.
use super::runner::apply_ad;
use crate::rulate_publishing::{browser::RulatePage, runner::PublishClock};
use fuul_storage_core::{
    project_store::{advertising::AdApproval, publishing::PublicationTarget, ProjectStore},
    Result,
};
use serde_json::{json, Value};

pub(crate) fn after_publish(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &impl PublishClock,
    target: &PublicationTarget,
    paid: bool,
    id: i64,
    approved: &AdApproval,
) -> Result<Value> {
    if !approved.options.enabled(paid) {
        return Ok(json!({"status":"DISABLED"}));
    }
    let current = store.review_publication_ads(target.account, target.project, approved.options)?;
    if current == *approved && approved.candidates == 0 {
        return Ok(json!({"status":"SKIPPED_EMPTY_POOL"}));
    }
    // Even a stop before opening the advertisement editor leaves a repair
    // task. The source chapter remains published and never needs recreation.
    store.mark_publication_ad_pending(target.account, target.project, id)?;
    if current != *approved {
        return Ok(json!({"status":"REVIEW_REQUIRED","error":"advertisement pool changed"}));
    }
    if clock.stopped() {
        return Ok(json!({"status":"STOPPED"}));
    }
    let result = store
        .plan_chapter_ad(target.account, target.project, id)
        .and_then(|task| apply_ad(store, page, &task));
    Ok(match result {
        Ok(receipt) => json!({"status":"SAVED","receipt":receipt}),
        Err(error) => json!({"status":"REVIEW_REQUIRED","error":error.to_string()}),
    })
}
