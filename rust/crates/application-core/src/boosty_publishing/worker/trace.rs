//! Route synchronous stage events through the same metadata-only worker sink.
use super::model::BoostyWorkerEvent;
use crate::boosty_publishing::page::{BoostyTrace, Control};
use chrono::NaiveDateTime;
use std::cell::RefCell;

pub(super) struct TraceControl<'a, F> {
    inner: &'a dyn Control,
    emit: &'a RefCell<F>,
}

impl<'a, F: FnMut(BoostyWorkerEvent)> TraceControl<'a, F> {
    pub(super) fn new(inner: &'a dyn Control, emit: &'a RefCell<F>) -> Self {
        Self { inner, emit }
    }
}

impl<F: FnMut(BoostyWorkerEvent)> Control for TraceControl<'_, F> {
    fn stopped(&self) -> bool {
        self.inner.stopped()
    }

    fn local_now(&self) -> NaiveDateTime {
        self.inner.local_now()
    }

    fn trace(&self, event: BoostyTrace) {
        (self.emit.borrow_mut())(BoostyWorkerEvent::Stage(event));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::boosty_publishing::page::{BoostyStage, BoostyStagePhase};
    use std::cell::Cell;

    struct Clock(Cell<bool>);
    impl Control for Clock {
        fn stopped(&self) -> bool {
            self.0.get()
        }

        fn local_now(&self) -> NaiveDateTime {
            NaiveDateTime::default()
        }
    }

    #[test]
    fn trace_is_forwarded_without_changing_clock_or_stop() {
        let clock = Clock(Cell::new(false));
        let mut events = Vec::new();
        let emit = RefCell::new(|event| events.push(event));
        let control = TraceControl::new(&clock, &emit);
        let trace = BoostyTrace {
            post_id: Some(17),
            stage: BoostyStage::Body,
            phase: BoostyStagePhase::Started,
        };
        control.trace(trace);
        assert_eq!(control.local_now(), clock.local_now());
        assert!(!control.stopped());
        clock.0.set(true);
        assert!(control.stopped());
        drop(emit);
        assert!(matches!(events.as_slice(), [BoostyWorkerEvent::Stage(value)] if *value == trace));
    }
}
