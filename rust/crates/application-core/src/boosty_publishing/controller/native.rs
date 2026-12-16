//! Bind the selected account's owned Chromium session to the queue protocol.
use super::{
    model::{BoostyQueueEvent, BoostyQueueReport, BoostyQueueSelection},
    queue,
};
use crate::boosty_publishing::{
    native::{BoostyBrowser, BoostyDomEvidence},
    page::{trace_step, BoostyStage, Control},
    profile::{BoostyBrowserConfig, BoostyProfile},
    runner::publish_scoped,
};
use fuul_storage_core::{project_store::ProjectStore, Result};

pub(super) fn profile(store: &ProjectStore, account: i64) -> Result<BoostyProfile> {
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
    evidence: BoostyDomEvidence<'_>,
    mut emit: impl FnMut(BoostyQueueEvent),
) -> Result<BoostyQueueReport> {
    let now = control.local_now().format("%Y-%m-%dT%H:%M:%S").to_string();
    let ids = trace_step(control, None, BoostyStage::QueueAdmission, || {
        store.select_boosty_queue_at(
            selection.project_id,
            selection.account_id,
            &selection.post_ids,
            &now,
        )
    })?;
    evidence.validate()?;
    let profile = profile(store, selection.account_id)?;
    if control.stopped() {
        emit(BoostyQueueEvent::Started { total: ids.len() });
        let report = queue::run(&ids, control, |_| unreachable!(), &mut emit);
        finish(&report, &mut emit);
        return Ok(report);
    }
    let mut session = trace_step(control, None, BoostyStage::ProfileLaunch, || {
        profile.launch(config)
    })?;
    emit(BoostyQueueEvent::Started { total: ids.len() });
    let mut report = queue::run(
        &ids,
        control,
        |id| {
            let mut page =
                BoostyBrowser::new(session.page()?, control, profile.creator(), evidence)?;
            publish_scoped(
                store,
                &mut page,
                control,
                id,
                selection.project_id,
                profile.account(),
            )
        },
        &mut emit,
    );
    if let Err(error) = session.close() {
        report.cleanup_warning = Some(error);
    }
    finish(&report, &mut emit);
    Ok(report)
}
