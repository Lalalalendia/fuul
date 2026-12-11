//! Execute only the admitted, ordered IDs. Stop on the first failure.
use super::model::{BoostyQueueEvent, BoostyQueueReport, BoostyQueueStop};
use crate::boosty_publishing::{page::Control, runner::PublishResult};
use fuul_storage_core::Result;

fn reason(result: &PublishResult) -> BoostyQueueStop {
    match result {
        PublishResult::Scheduled { .. } => BoostyQueueStop::Completed,
        PublishResult::Cancelled => BoostyQueueStop::Cancelled,
        PublishResult::Failed(_) => BoostyQueueStop::FailedBeforeClick,
        PublishResult::Uncertain(_) => BoostyQueueStop::NeedsReview,
    }
}

pub(super) fn run(
    selected: &[i64],
    control: &dyn Control,
    mut attempt: impl FnMut(i64) -> Result<PublishResult>,
    emit: &mut impl FnMut(BoostyQueueEvent),
) -> BoostyQueueReport {
    let total = selected.len();
    let mut report = BoostyQueueReport {
        selected: total,
        results: Vec::new(),
        reason: BoostyQueueStop::Completed,
        cleanup_warning: None,
    };
    for (offset, &id) in selected.iter().enumerate() {
        if control.stopped() {
            report.reason = BoostyQueueStop::Cancelled;
            break;
        }
        emit(BoostyQueueEvent::PostStarted {
            post_id: id,
            position: offset + 1,
            total,
        });
        if control.stopped() {
            report.reason = BoostyQueueStop::Cancelled;
            break;
        }
        let result = match attempt(id) {
            Ok(result) => result,
            Err(_) => {
                // Storage may have failed after a real write. Never fabricate
                // a retryable result or continue to later parts.
                report.reason = BoostyQueueStop::WorkerFault { post_id: id };
                break;
            }
        };
        report.reason = reason(&result);
        report.results.push((id, result));
        emit(BoostyQueueEvent::PostFinished {
            post_id: id,
            completed: total - report.remaining(),
            total,
        });
        if report.reason != BoostyQueueStop::Completed {
            break;
        }
    }
    report
}

#[cfg(test)]
mod tests;
