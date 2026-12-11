//! Dispatch real native operations using a connection opened on the worker.
use super::{
    journal::Journal,
    model::{BoostyOperation, BoostyWorkerEvent, BoostyWorkerOutcome, BoostyWorkerRequest},
    trace::TraceControl,
    visible,
};
use crate::boosty_publishing::{
    controller::{run_boosty_queue, sync_boosty_levels, BoostyRunControl, BoostyStopSignal},
    onboarding::create_boosty_profile,
    page::Control,
};
use chrono::NaiveDateTime;
use fuul_storage_core::project_store::ProjectStore;
use std::{cell::RefCell, sync::mpsc::Sender};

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
    let mut journal = Some(Journal::start(&request.database, &request.operation)?);
    if let Some(log) = &journal {
        let _ = events.send(BoostyWorkerEvent::JournalOpened(log.path().to_path_buf()));
    }
    let outcome = {
        let emit = RefCell::new(|event| {
            if let Some(log) = &mut journal {
                if log.progress(&event).is_err() {
                    journal = None;
                    let _ = events.send(BoostyWorkerEvent::JournalWarning);
                }
            }
            let _ = events.send(event);
        });
        let traced = TraceControl::new(&control, &emit);
        execute(&mut store, request, &traced, &mut |event| {
            (emit.borrow_mut())(event)
        })
    };
    if let Some(mut log) = journal {
        if log.finish(&outcome).is_err() {
            let _ = events.send(BoostyWorkerEvent::JournalWarning);
        }
    }
    outcome
}

fn execute(
    store: &mut ProjectStore,
    request: BoostyWorkerRequest,
    control: &dyn Control,
    emit: &mut impl FnMut(BoostyWorkerEvent),
) -> Result<BoostyWorkerOutcome, String> {
    let config = request.browser;
    match request.operation {
        BoostyOperation::Publish {
            selection,
            evidence,
        } => {
            let report = run_boosty_queue(store, &selection, control, config, evidence, |event| {
                emit(BoostyWorkerEvent::Queue(event))
            })
            .map_err(|e| e.to_string())?;
            Ok(BoostyWorkerOutcome::Queue(report))
        }
        BoostyOperation::SyncLevels {
            account_id,
            evidence,
        } => {
            let levels = sync_boosty_levels(store, account_id, control, config, evidence)
                .map_err(|e| e.to_string())?;
            Ok(BoostyWorkerOutcome::Levels(levels))
        }
        BoostyOperation::InspectForm {
            selection,
            evidence,
        } => visible::inspect(store, &selection, control, config, evidence, emit),
        BoostyOperation::ManualProfile { account_id } => {
            visible::manual(store, account_id, control, config, emit)
        }
        BoostyOperation::CreateProfile { creator_slug } => {
            if control.stopped() {
                return Ok(BoostyWorkerOutcome::CancelledBeforeStart);
            }
            let account_id = create_boosty_profile(store, &config.profiles_root, &creator_slug)
                .map_err(|e| e.to_string())?;
            Ok(BoostyWorkerOutcome::ProfileCreated { account_id })
        }
    }
}
