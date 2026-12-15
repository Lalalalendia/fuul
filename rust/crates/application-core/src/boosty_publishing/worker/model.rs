//! Owned commands and metadata-only events across the UI/worker boundary.
use crate::boosty_publishing::{
    controller::{BoostyQueueEvent, BoostyQueueReport, BoostyQueueSelection},
    native::BoostyDomEvidence,
    page::BoostyTrace,
    profile::BoostyBrowserConfig,
};
use serde_json::Value;
use std::path::PathBuf;

pub enum BoostyOperation {
    Publish {
        selection: BoostyQueueSelection,
        evidence: BoostyDomEvidence<'static>,
    },
    SyncLevels {
        account_id: i64,
        evidence: BoostyDomEvidence<'static>,
    },
    InspectForm {
        selection: BoostyQueueSelection,
        evidence: BoostyDomEvidence<'static>,
    },
    ManualProfile {
        account_id: i64,
    },
    /// Explicit new account and profile, without opening a browser.
    CreateProfile {
        creator_slug: String,
    },
}

pub struct BoostyWorkerRequest {
    pub database: PathBuf,
    pub browser: BoostyBrowserConfig,
    pub operation: BoostyOperation,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum BoostyVisibleEnd {
    StopRequested,
    WindowsClosed,
    ObservationLost,
}

#[derive(Debug)]
pub enum BoostyWorkerOutcome {
    Queue(BoostyQueueReport),
    Levels(Vec<Value>),
    ProfileCreated {
        account_id: i64,
    },
    VisibleEnded {
        reason: BoostyVisibleEnd,
        cleanup_warning: Option<String>,
    },
    CancelledBeforeStart,
}

#[derive(Debug)]
pub enum BoostyWorkerEvent {
    /// Local metadata-only diagnostics; SQLite remains publication authority.
    JournalOpened(PathBuf),
    JournalWarning,
    Queue(BoostyQueueEvent),
    Stage(BoostyTrace),
    ManualProfileReady,
    InspectionReady {
        post_id: i64,
    },
    Finished(std::result::Result<BoostyWorkerOutcome, String>),
}
