//! One CAS-claimed post, one submit, durable settlement.
use super::{
    form::{parse_post, post_id, prepare, Post},
    page::{trace_step, BoostyPage, BoostyStage, Control},
};
use fuul_source_core::boosty::canonical_url;
use fuul_storage_core::{
    project_store::{
        boosty::{Claim, Outcome},
        ProjectStore,
    },
    Result,
};

#[derive(Debug, Eq, PartialEq)]
pub enum PublishResult {
    Cancelled,
    Failed(String),
    Uncertain(String),
    Scheduled { url: String },
}

pub(super) fn drive(
    page: &mut impl BoostyPage,
    control: &dyn Control,
    post: &Post<'_>,
) -> PublishResult {
    let title = match prepare(page, control, post) {
        Ok(title) => title,
        Err(_) if control.stopped() => return PublishResult::Cancelled,
        Err(error) => return PublishResult::Failed(error),
    };
    if control.stopped() {
        return PublishResult::Cancelled;
    }
    // Beyond this boundary a timeout is never a safe retry. Stop is ignored
    // while obtaining the receipt so a verified write can still be recorded.
    if let Err(error) = trace_step(control, post.id, BoostyStage::SubmitAttempt, || {
        page.submit()
    }) {
        return PublishResult::Uncertain(error);
    }
    match trace_step(control, post.id, BoostyStage::Receipt, || {
        let receipt = page.receipt()?;
        if receipt.title != title || receipt.scheduled_at != Some(post.date) {
            return Err("Boosty receipt title or schedule mismatch".into());
        }
        canonical_url(&receipt.url, post.creator)
            .map_err(|_| "Boosty receipt creator or URL mismatch".to_owned())
    }) {
        Ok(url) => PublishResult::Scheduled { url },
        Err(error) => PublishResult::Uncertain(error),
    }
}

fn settle(store: &mut ProjectStore, claim: &Claim, result: PublishResult) -> Result<PublishResult> {
    let outcome = match &result {
        PublishResult::Cancelled => Outcome::CancelledBeforeClick,
        PublishResult::Failed(error) => Outcome::FailedBeforeClick(error),
        PublishResult::Uncertain(error) => Outcome::Uncertain(error),
        PublishResult::Scheduled { url } => Outcome::Confirmed {
            url,
            scheduled: true,
        },
    };
    match store.finish_boosty_post(claim, outcome) {
        Ok(()) => Ok(result),
        Err(error) if matches!(result, PublishResult::Scheduled { .. }) => {
            // A confirmed remote write whose local settlement failed is
            // never a failed-before-click result. Preserve the no-retry gate.
            let message = format!("Boosty receipt settlement failed: {error}");
            store.finish_boosty_post(claim, Outcome::Uncertain(&message))?;
            Ok(PublishResult::Uncertain(message))
        }
        Err(error) => Err(error),
    }
}

/// Caller chooses a ready post and its creator's dedicated browser worker.
/// This function never calls a browser for an ineligible or already linked post.
pub fn publish_one(
    store: &mut ProjectStore,
    page: &mut impl BoostyPage,
    control: &dyn Control,
    post_id: i64,
    account_id: i64,
) -> Result<PublishResult> {
    if control.stopped() {
        return Ok(PublishResult::Cancelled);
    }
    let claim = trace_step(control, Some(post_id), BoostyStage::Claim, || {
        store.claim_boosty_post(post_id, account_id)
    })?;
    drive_claim(store, page, control, &claim)
}

pub(super) fn publish_scoped(
    store: &mut ProjectStore,
    page: &mut impl BoostyPage,
    control: &dyn Control,
    post_id: i64,
    project_id: i64,
    account_id: i64,
) -> Result<PublishResult> {
    if control.stopped() {
        return Ok(PublishResult::Cancelled);
    }
    let claim = trace_step(control, Some(post_id), BoostyStage::Claim, || {
        store.claim_boosty_post_for_project(post_id, project_id, account_id)
    })?;
    drive_claim(store, page, control, &claim)
}

fn drive_claim(
    store: &mut ProjectStore,
    page: &mut impl BoostyPage,
    control: &dyn Control,
    claim: &Claim,
) -> Result<PublishResult> {
    let result = match parse_post(control, claim.creator(), claim.row()) {
        Ok(post) => drive(page, control, &post),
        Err(error) => PublishResult::Failed(error),
    };
    trace_step(
        control,
        post_id(claim.row()),
        BoostyStage::Settlement,
        || settle(store, claim, result),
    )
}
