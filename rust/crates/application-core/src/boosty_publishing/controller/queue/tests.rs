use super::run;
use crate::boosty_publishing::{
    controller::model::{BoostyQueueEvent, BoostyQueueStop, BoostyRunControl, BoostyStopSignal},
    page::Control,
    runner::PublishResult,
};
use chrono::NaiveDateTime;
use std::cell::RefCell;

fn clock() -> NaiveDateTime {
    NaiveDateTime::parse_from_str("2031-02-01T12:00", "%Y-%m-%dT%H:%M").unwrap()
}

fn confirmed() -> PublishResult {
    PublishResult::Scheduled {
        url: "https://boosty.to/owner/posts/abcdef1234".into(),
    }
}

#[test]
fn queue_stops_after_first_failed_or_uncertain_part() {
    for uncertain in [false, true] {
        let control = BoostyRunControl::new(BoostyStopSignal::default(), clock);
        let mut called = Vec::new();
        let mut events = Vec::new();
        let report = run(
            &[1, 2, 3, 4],
            &control,
            |id| {
                called.push(id);
                if id == 1 {
                    return Ok(confirmed());
                }
                Ok(if uncertain {
                    PublishResult::Uncertain("review".into())
                } else {
                    PublishResult::Failed("form".into())
                })
            },
            &mut |event| events.push(event),
        );
        assert_eq!(called, [1, 2]);
        assert_eq!(report.confirmed(), 1);
        assert_eq!(report.remaining(), 2);
        assert_eq!(
            report.reason,
            if uncertain {
                BoostyQueueStop::NeedsReview
            } else {
                BoostyQueueStop::FailedBeforeClick
            }
        );
        assert_eq!(
            events.last(),
            Some(&BoostyQueueEvent::PostFinished {
                post_id: 2,
                completed: 2,
                total: 4
            })
        );
    }
}

#[test]
fn stop_before_attempt_and_after_receipt_never_retries() {
    let stop = BoostyStopSignal::default();
    let control = BoostyRunControl::new(stop.clone(), clock);
    let mut called = Vec::new();
    let report = run(
        &[1, 2],
        &control,
        |id| {
            called.push(id);
            stop.request_stop();
            Ok(confirmed())
        },
        &mut |_| {},
    );
    assert_eq!(called, [1]);
    assert_eq!(report.confirmed(), 1);
    assert_eq!(report.remaining(), 1);
    assert_eq!(report.reason, BoostyQueueStop::Cancelled);
    assert!(control.stopped());
    let report = run(
        &[1, 2],
        &control,
        |_| panic!("cancelled worker called"),
        &mut |_| {},
    );
    assert_eq!(report.remaining(), 2);
}

#[test]
fn cancelled_item_is_not_counted_as_completed() {
    let control = BoostyRunControl::new(BoostyStopSignal::default(), clock);
    let report = run(
        &[1, 2],
        &control,
        |_| Ok(PublishResult::Cancelled),
        &mut |_| {},
    );
    assert_eq!(report.reason, BoostyQueueStop::Cancelled);
    assert_eq!(report.remaining(), 2);
}

#[test]
fn storage_fault_leaves_current_item_unresolved_and_stops() {
    let control = BoostyRunControl::new(BoostyStopSignal::default(), clock);
    let calls = RefCell::new(Vec::new());
    let report = run(
        &[1, 2, 3],
        &control,
        |id| {
            calls.borrow_mut().push(id);
            if id == 1 {
                Ok(confirmed())
            } else {
                Err("settlement failed".into())
            }
        },
        &mut |_| {},
    );
    assert_eq!(*calls.borrow(), [1, 2]);
    assert_eq!(report.confirmed(), 1);
    assert_eq!(report.remaining(), 2);
    assert_eq!(report.reason, BoostyQueueStop::WorkerFault { post_id: 2 });
}
