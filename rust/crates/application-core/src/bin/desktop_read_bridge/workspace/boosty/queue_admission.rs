//! Query the exact reviewed queue and isolated account before any browser work.
use super::{clock::Clock, environment, evidence::Evidence};
use fuul_application_core::boosty_publishing::{BoostyProfile, Control};
use fuul_storage_core::{
    project_store::{publication_review::BoostyReviewRequest, ProjectStore},
    Result,
};
use serde::Deserialize;
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    pub(super) selection: BoostyReviewRequest,
    pub(super) expected: String,
    pub(super) consent: String,
    pub(super) evidence: Evidence,
    pub(super) timezone: String,
    pub(super) now: String,
}

pub(super) fn validate_request(req: &Request, project: i64) -> Result<()> {
    if req.consent != "PUBLISH_VERIFIED_BOOSTY_QUEUE"
        || req.selection.project != project
        || req.selection.account <= 0
        || req.selection.posts.is_empty()
        || req.selection.posts.len() > 32
    {
        return Err("explicit scoped Boosty queue required".into());
    }
    Ok(())
}

pub(super) fn admit(
    root: &Path,
    store: &ProjectStore,
    owner: i64,
    req: &Request,
    clock: &Clock,
) -> Result<BoostyProfile> {
    if store.get_project(req.selection.project)?["account_id"] != owner {
        return Err("Boosty project outside selected Rulate owner".into());
    }
    let review = store.review_boosty(
        &req.selection,
        &clock.local_now().format("%Y-%m-%dT%H:%M:%S").to_string(),
    )?;
    review.require(&req.expected)?;
    clock.validate_dates(&review)?;
    let profile = environment::native_profile(root, store, req.selection.account)?;
    req.evidence.reference(profile.creator())?;
    Ok(profile)
}
