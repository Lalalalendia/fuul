//! Keep visible manual and form-test sessions on the owning synchronous thread.
use super::model::{BoostyVisibleEnd, BoostyWorkerEvent, BoostyWorkerOutcome};
use crate::{
    boosty_publishing::{
        controller::{prepare_saved_form, BoostyQueueSelection},
        native::BoostyDomEvidence,
        page::Control,
        profile::{BoostyBrowserConfig, BoostyProfile},
    },
    browser_runtime::BrowserSession,
};
use fuul_storage_core::project_store::ProjectStore;
use std::{sync::mpsc::Sender, thread, time::Duration};

fn wait_windows(session: &mut BrowserSession, control: &dyn Control) -> BoostyVisibleEnd {
    loop {
        if control.stopped() {
            return BoostyVisibleEnd::StopRequested;
        }
        match session.page().and_then(|page| page.window_count()) {
            Ok(0) => return BoostyVisibleEnd::WindowsClosed,
            Err(_) => return BoostyVisibleEnd::ObservationLost,
            Ok(_) => thread::sleep(Duration::from_millis(400)),
        }
    }
}

fn close(mut session: BrowserSession, control: &dyn Control) -> BoostyWorkerOutcome {
    let reason = wait_windows(&mut session, control);
    BoostyWorkerOutcome::VisibleEnded {
        reason,
        cleanup_warning: session.close().err(),
    }
}

pub(super) fn inspect(
    store: &ProjectStore,
    selection: &BoostyQueueSelection,
    control: &dyn Control,
    config: BoostyBrowserConfig,
    evidence: BoostyDomEvidence,
    events: &Sender<BoostyWorkerEvent>,
) -> Result<BoostyWorkerOutcome, String> {
    let prepared = prepare_saved_form(store, selection, control, config, evidence)
        .map_err(|e| e.to_string())?;
    // The full readback stays local to the worker. Do not copy chapter bodies
    // into the UI event queue. This is inspection, not a publication receipt.
    let post_id = selection.post_ids[0];
    let _ = events.send(BoostyWorkerEvent::InspectionReady { post_id });
    Ok(close(prepared.session, control))
}

pub(super) fn manual(
    store: &ProjectStore,
    account_id: i64,
    control: &dyn Control,
    config: BoostyBrowserConfig,
    events: &Sender<BoostyWorkerEvent>,
) -> Result<BoostyWorkerOutcome, String> {
    if control.stopped() {
        return Ok(BoostyWorkerOutcome::CancelledBeforeStart);
    }
    let row = store
        .boosty_account(account_id)
        .map_err(|e| e.to_string())?;
    let profile = BoostyProfile::from_row(&row)?;
    let session = profile.open_manual(config)?;
    // No claim of successful authentication. No navigation after opening;
    // the user can sign in or switch tabs normally.
    let _ = events.send(BoostyWorkerEvent::ManualProfileReady);
    Ok(close(session, control))
}
