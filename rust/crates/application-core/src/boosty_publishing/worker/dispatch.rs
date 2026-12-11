//! Dispatch real native operations using a connection opened on the worker.
use super::{
    model::{BoostyOperation, BoostyWorkerEvent, BoostyWorkerOutcome, BoostyWorkerRequest},
    visible,
};
use crate::boosty_publishing::{
    controller::{run_boosty_queue, sync_boosty_levels, BoostyRunControl, BoostyStopSignal},
    page::Control,
};
use chrono::NaiveDateTime;
use fuul_storage_core::project_store::ProjectStore;
use std::sync::mpsc::Sender;

pub(super) fn run(
    request: BoostyWorkerRequest,
    local_now: impl Fn() -> NaiveDateTime,
    stop: BoostyStopSignal,
    events: &Sender<BoostyWorkerEvent>,
) -> Result<BoostyWorkerOutcome, String> {
    let control = BoostyRunControl::new(stop, local_now);
    if control.stopped() {
        return Ok(BoostyWorkerOutcome::CancelledBeforeStart);
    }
    let mut store = ProjectStore::open_existing(&request.database)
        .map_err(|e| format!("cannot open existing Boosty database: {e}"))?;
    let config = request.browser;
    match request.operation {
        BoostyOperation::Publish {
            selection,
            evidence,
        } => {
            let report = run_boosty_queue(
                &mut store,
                &selection,
                &control,
                config,
                evidence,
                |event| {
                    let _ = events.send(BoostyWorkerEvent::Queue(event));
                },
            )
            .map_err(|e| e.to_string())?;
            Ok(BoostyWorkerOutcome::Queue(report))
        }
        BoostyOperation::SyncLevels {
            account_id,
            evidence,
        } => {
            let levels = sync_boosty_levels(&mut store, account_id, &control, config, evidence)
                .map_err(|e| e.to_string())?;
            Ok(BoostyWorkerOutcome::Levels(levels))
        }
        BoostyOperation::InspectForm {
            selection,
            evidence,
        } => visible::inspect(&store, &selection, &control, config, evidence, events),
        BoostyOperation::ManualProfile { account_id } => {
            visible::manual(&store, account_id, &control, config, events)
        }
    }
}
