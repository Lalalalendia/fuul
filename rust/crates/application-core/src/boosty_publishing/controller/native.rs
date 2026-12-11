//! Bind the selected account's owned Chromium session to the queue protocol.
use super::{model::*, queue};
use crate::boosty_publishing::{
    form::{prepare_only, Post},
    native::{BoostyBrowser, BoostyDomEvidence, BoostyForm},
    page::{Access, Control},
    profile::{BoostyBrowserConfig, BoostyProfile},
    runner::publish_scoped,
};
use fuul_storage_core::{project_store::ProjectStore, Result};
use serde_json::Value;

fn profile(store: &ProjectStore, account: i64) -> Result<BoostyProfile> {
    let row = store.boosty_account(account)?;
    Ok(BoostyProfile::from_row(&row)?)
}

fn finish(report: &BoostyQueueReport, emit: &mut impl FnMut(BoostyQueueEvent)) {
    emit(BoostyQueueEvent::Finished {
        reason: report.reason,
        remaining: report.remaining(),
    });
}

/// Must be called from an exclusive application worker, not a GUI event
/// handler. Only ready posts can run; failed/uncertain rows require reviewed
/// retry in the existing store. No implicit recovery while workers are active.
pub fn run_boosty_queue(
    store: &mut ProjectStore,
    selection: &BoostyQueueSelection,
    control: &dyn Control,
    config: BoostyBrowserConfig,
    evidence: BoostyDomEvidence,
    mut emit: impl FnMut(BoostyQueueEvent),
) -> Result<BoostyQueueReport> {
    let ids = store.select_boosty_queue(
        selection.project_id, selection.account_id, &selection.post_ids,
    )?;
    evidence.validate()?;
    let profile = profile(store, selection.account_id)?;
    if control.stopped() {
        emit(BoostyQueueEvent::Started { total: ids.len() });
        let report = queue::run(&ids, control, |_| unreachable!(), &mut emit);
        finish(&report, &mut emit);
        return Ok(report);
    }
    let mut session = profile.launch(config)?;
    emit(BoostyQueueEvent::Started { total: ids.len() });
    let mut report = queue::run(&ids, control, |id| {
        let mut page = BoostyBrowser::new(session.page()?, control, profile.creator(), evidence)?;
        publish_scoped(store, &mut page, control, id, selection.project_id, profile.account())
    }, &mut emit);
    if let Err(error) = session.close() {
        report.cleanup_warning = Some(error);
    }
    finish(&report, &mut emit);
    Ok(report)
}

/// Exact ready selection, same real preparation path, no claim or submit.
/// The returned session is owned by the worker until inspection is finished.
pub fn prepare_saved_form(
    store: &ProjectStore,
    selection: &BoostyQueueSelection,
    control: &dyn Control,
    mut config: BoostyBrowserConfig,
    evidence: BoostyDomEvidence,
) -> Result<PreparedBoostyForm> {
    let ids = store.select_boosty_queue(
        selection.project_id, selection.account_id, &selection.post_ids,
    )?;
    if ids.len() != 1 || control.stopped() {
        return Err("select one ready Boosty part for inspection".into());
    }
    evidence.validate()?;
    let profile = profile(store, selection.account_id)?;
    let row = store.boosty_post(ids[0])?;
    if row["project_id"] != selection.project_id || row["account_id"] != profile.account()
        || row["status"] != "ready" || row["remote_url"] != ""
    {
        return Err("Boosty inspection selection changed".into());
    }
    Post::from_row(profile.creator(), &row)?.check_date(control)?;
    config.headless = false;
    let mut session = profile.launch(config)?;
    let snapshot = {
        let mut page = BoostyBrowser::new(session.page()?, control, profile.creator(), evidence)?;
        prepare_only(&mut page, control, profile.creator(), &row)?
    };
    Ok(PreparedBoostyForm { session, snapshot })
}

/// Observe a complete nonempty subscription list under the actual creator.
/// Unknown or interrupted observation never deactivates cached levels.
pub fn sync_boosty_levels(
    store: &mut ProjectStore,
    account: i64,
    control: &dyn Control,
    config: BoostyBrowserConfig,
    evidence: BoostyDomEvidence,
) -> Result<Vec<Value>> {
    if control.stopped() {
        return Err("Boosty level synchronization stopped".into());
    }
    evidence.validate()?;
    let profile = profile(store, account)?;
    let mut session = profile.launch(config)?;
    let observed = {
        let form = BoostyForm::open(session.page()?, profile.creator())?;
        form.observe_identity(profile.creator(), evidence.owner_link)?;
        if control.stopped() {
            return Err("Boosty level synchronization stopped".into());
        }
        // Do not change access or overwrite a preexisting draft to discover
        // levels. A form without an active subscription widget is an error.
        if form.read_access()? != Access::Subscribers {
            return Err("subscription widget not available in current form".into());
        }
        let rows = form.discover_levels()?;
        form.observe_identity(profile.creator(), evidence.owner_link)?;
        rows
    };
    session.close()?;
    if control.stopped() {
        return Err("Boosty level synchronization stopped".into());
    }
    let levels = store.replace_boosty_levels(account, &observed)?;
    store.boosty_auth_status(account, "authorized")?;
    Ok(levels)
}
