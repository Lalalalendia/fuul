//! Typed operation boundaries and a cloneable cooperative stop signal.
use crate::{
    boosty_publishing::{
        page::{Control, FormSnapshot},
        runner::PublishResult,
    },
    browser_runtime::BrowserSession,
};
use chrono::NaiveDateTime;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

#[derive(Clone, Default)]
pub struct BoostyStopSignal(Arc<AtomicBool>);

impl BoostyStopSignal {
    pub fn request_stop(&self) {
        self.0.store(true, Ordering::Release);
    }

    pub fn stopped(&self) -> bool {
        self.0.load(Ordering::Acquire)
    }
}

/// The caller supplies the same local wall-clock timezone as Chromium.
/// A fresh stop token belongs to each operation; it is never reset.
pub struct BoostyRunControl<F> {
    stop: BoostyStopSignal,
    now: F,
}

impl<F: Fn() -> NaiveDateTime> BoostyRunControl<F> {
    pub fn new(stop: BoostyStopSignal, now: F) -> Self {
        Self { stop, now }
    }
}

impl<F: Fn() -> NaiveDateTime> Control for BoostyRunControl<F> {
    fn stopped(&self) -> bool {
        self.stop.stopped()
    }

    fn local_now(&self) -> NaiveDateTime {
        (self.now)()
    }
}

#[derive(Clone, Debug)]
pub struct BoostyQueueSelection {
    pub project_id: i64,
    pub account_id: i64,
    pub post_ids: Vec<i64>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum BoostyQueueStop {
    Completed,
    Cancelled,
    FailedBeforeClick,
    NeedsReview,
    WorkerFault { post_id: i64 },
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum BoostyQueueEvent {
    Started {
        total: usize,
    },
    PostStarted {
        post_id: i64,
        position: usize,
        total: usize,
    },
    PostFinished {
        post_id: i64,
        completed: usize,
        total: usize,
    },
    Finished {
        reason: BoostyQueueStop,
        remaining: usize,
    },
}

#[derive(Debug)]
pub struct BoostyQueueReport {
    pub selected: usize,
    /// Only outcomes whose SQLite settlement returned successfully.
    pub results: Vec<(i64, PublishResult)>,
    pub reason: BoostyQueueStop,
    /// A cleanup failure never invalidates already-settled remote receipts.
    pub cleanup_warning: Option<String>,
}

impl BoostyQueueReport {
    /// Includes cancelled and unresolved items, excludes settled failures.
    pub fn remaining(&self) -> usize {
        self.selected.saturating_sub(
            self.results
                .iter()
                .filter(|(_, r)| !matches!(r, PublishResult::Cancelled))
                .count(),
        )
    }

    pub fn confirmed(&self) -> usize {
        self.results
            .iter()
            .filter(|(_, r)| matches!(r, PublishResult::Scheduled { .. }))
            .count()
    }
}

/// No-submit form inspection keeps the owned profile/session alive until the
/// caller explicitly closes it. Do not retain it alongside another worker.
pub struct PreparedBoostyForm {
    pub session: BrowserSession,
    pub snapshot: FormSnapshot,
}
