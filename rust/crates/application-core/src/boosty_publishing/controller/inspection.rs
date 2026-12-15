//! Explicit no-submit form inspection.
use super::{
    model::{BoostyQueueSelection, PreparedBoostyForm},
    native::profile,
};
use crate::boosty_publishing::{
    form::{parse_post, prepare_post_only},
    native::{BoostyBrowser, BoostyDomEvidence},
    page::{trace_step, BoostyStage, Control},
    profile::BoostyBrowserConfig,
};
use fuul_storage_core::{project_store::ProjectStore, Result};

/// Exact ready selection, same real preparation path, no claim or submit.
/// The returned session is owned by the worker until inspection is finished.
pub fn prepare_saved_form(
    store: &ProjectStore,
    selection: &BoostyQueueSelection,
    control: &dyn Control,
    mut config: BoostyBrowserConfig,
    evidence: BoostyDomEvidence<'_>,
) -> Result<PreparedBoostyForm> {
    let ids = store.select_boosty_queue(
        selection.project_id,
        selection.account_id,
        &selection.post_ids,
    )?;
    if ids.len() != 1 || control.stopped() {
        return Err("select one ready Boosty part for inspection".into());
    }
    evidence.validate()?;
    let profile = profile(store, selection.account_id)?;
    let row = store.boosty_post(ids[0])?;
    if row["project_id"] != selection.project_id
        || row["account_id"] != profile.account()
        || row["status"] != "ready"
        || row["remote_url"] != ""
    {
        return Err("Boosty inspection selection changed".into());
    }
    let post = parse_post(control, profile.creator(), &row)?;
    trace_step(control, post.id, BoostyStage::Preflight, || {
        post.check_date(control)
    })?;
    config.headless = false;
    let mut session = trace_step(control, post.id, BoostyStage::ProfileLaunch, || {
        profile.launch(config)
    })?;
    let snapshot = {
        let mut page = BoostyBrowser::new(session.page()?, control, profile.creator(), evidence)?;
        prepare_post_only(&mut page, control, &post)?
    };
    Ok(PreparedBoostyForm { session, snapshot })
}
