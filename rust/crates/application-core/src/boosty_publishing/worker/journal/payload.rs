//! Construct allowlisted diagnostics without serializing errors, paths or bodies.
use crate::boosty_publishing::{
    controller::{BoostyQueueEvent, BoostyQueueStop},
    worker::model::{BoostyOperation, BoostyVisibleEnd, BoostyWorkerEvent, BoostyWorkerOutcome},
};
use serde_json::{json, Value};

pub(super) fn start(operation: &BoostyOperation) -> Value {
    let (mode, account, project, count) = match operation {
        BoostyOperation::Publish { selection, .. } => (
            "queue",
            selection.account_id,
            selection.project_id,
            selection.post_ids.len(),
        ),
        BoostyOperation::InspectForm { selection, .. } => (
            "form_test",
            selection.account_id,
            selection.project_id,
            selection.post_ids.len(),
        ),
        BoostyOperation::SyncLevels { account_id, .. } => ("levels", *account_id, 0, 0),
        BoostyOperation::ManualProfile { account_id } => ("profile", *account_id, 0, 0),
        BoostyOperation::CreateProfile { .. } => ("profile_create", 0, 0, 0),
    };
    json!({"event":"run_started","mode":mode,"account_id":account,"project_id":project,"post_count":count})
}

fn reason(value: BoostyQueueStop) -> &'static str {
    match value {
        BoostyQueueStop::Completed => "completed",
        BoostyQueueStop::Cancelled => "cancelled",
        BoostyQueueStop::FailedBeforeClick => "failed_before_click",
        BoostyQueueStop::NeedsReview => "needs_review",
        BoostyQueueStop::WorkerFault { .. } => "worker_fault",
    }
}

fn queue(value: &BoostyQueueEvent) -> Value {
    match *value {
        BoostyQueueEvent::Started { total } => json!({"event":"queue_started","total":total}),
        BoostyQueueEvent::PostStarted {
            post_id,
            position,
            total,
        } => json!({"event":"post_started","post_id":post_id,"position":position,"total":total}),
        BoostyQueueEvent::PostFinished {
            post_id,
            completed,
            total,
        } => json!({"event":"post_finished","post_id":post_id,"completed":completed,"total":total}),
        BoostyQueueEvent::Finished {
            reason: stop,
            remaining,
        } => json!({"event":"queue_finished","status":reason(stop),"remaining":remaining}),
    }
}

pub(super) fn progress(event: &BoostyWorkerEvent) -> Option<Value> {
    Some(match event {
        BoostyWorkerEvent::Queue(value) => queue(value),
        BoostyWorkerEvent::Stage(trace) => json!({
            "event":"form_stage","post_id":trace.post_id,
            "stage":trace.stage.key(),"phase":trace.phase.key()
        }),
        BoostyWorkerEvent::InspectionReady { post_id } => {
            json!({"event":"inspection_ready","post_id":post_id})
        }
        BoostyWorkerEvent::ManualProfileReady => json!({"event":"manual_profile_ready"}),
        _ => return None,
    })
}

pub(super) fn finish(outcome: &Result<BoostyWorkerOutcome, String>) -> Value {
    match outcome {
        Ok(BoostyWorkerOutcome::Queue(report)) => {
            let mut row = json!({"event":"run_finished","status":reason(report.reason),
                "total":report.selected,"uploaded":report.confirmed(),"remaining":report.remaining(),
                "cleanup_warning":report.cleanup_warning.is_some()});
            if let BoostyQueueStop::WorkerFault { post_id } = report.reason {
                row["post_id"] = json!(post_id);
            }
            row
        }
        Ok(BoostyWorkerOutcome::ProfileCreated { account_id }) => {
            json!({"event":"run_finished","status":"profile_created","account_id":account_id})
        }
        Ok(BoostyWorkerOutcome::Levels(levels)) => {
            json!({"event":"run_finished","status":"levels_observed","total":levels.len()})
        }
        Ok(BoostyWorkerOutcome::VisibleEnded {
            reason,
            cleanup_warning,
        }) => {
            let status = match reason {
                BoostyVisibleEnd::StopRequested => "stop_requested",
                BoostyVisibleEnd::WindowsClosed => "windows_closed",
                BoostyVisibleEnd::ObservationLost => "observation_lost",
            };
            json!({"event":"run_finished","status":status,"cleanup_warning":cleanup_warning.is_some()})
        }
        Ok(BoostyWorkerOutcome::CancelledBeforeStart) => {
            json!({"event":"run_finished","status":"cancelled_before_start"})
        }
        Err(_) => json!({"event":"run_finished","status":"error"}),
    }
}
