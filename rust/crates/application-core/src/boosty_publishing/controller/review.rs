//! Revalidate the chosen creator, post body, access and calendar before
//! launching the existing browser queue. No change to its submit journal.
use super::{
    model::{BoostyQueueEvent, BoostyQueueReport, BoostyQueueSelection},
    native::run_boosty_queue,
};
use crate::boosty_publishing::{
    native::BoostyDomEvidence, page::Control, profile::BoostyBrowserConfig,
};
use fuul_storage_core::{
    project_store::{publication_review::BoostyReviewRequest, ProjectStore},
    Result,
};

pub fn run_boosty_reviewed_queue(
    store: &mut ProjectStore,
    request: &BoostyReviewRequest,
    expected: &str,
    control: &dyn Control,
    config: BoostyBrowserConfig,
    evidence: BoostyDomEvidence<'_>,
    emit: impl FnMut(BoostyQueueEvent),
) -> Result<BoostyQueueReport> {
    let now = control.local_now().format("%Y-%m-%dT%H:%M:%S").to_string();
    store.review_boosty(request, &now)?.require(expected)?;
    run_boosty_queue(
        store,
        &BoostyQueueSelection {
            project_id: request.project,
            account_id: request.account,
            post_ids: request.posts.clone(),
        },
        control,
        config,
        evidence,
        emit,
    )
}
