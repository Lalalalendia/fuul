//! The browser must report independently observed state, never echo requests.
use chrono::NaiveDateTime;

pub type BrowserResult<T> = Result<T, String>;

pub use fuul_source_core::boosty::AccessMode as Access;

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct FormIdentity {
    pub url: String,
    /// Authenticated creator verified from the live site's owner controls.
    pub creator: String,
    pub authenticated: bool,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct FormSnapshot {
    pub identity: FormIdentity,
    pub title: String,
    pub blocks: Vec<String>,
    pub access: Access,
    pub level: Option<String>,
    pub scheduled_at: Option<NaiveDateTime>,
    pub submit_ready: bool,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Receipt {
    pub url: String,
    pub title: String,
    pub scheduled_at: Option<NaiveDateTime>,
}

/// Allowlisted stages only; no chapter payloads or arbitrary error text.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum BoostyStage {
    QueueAdmission,
    ProfileLaunch,
    Claim,
    Payload,
    Preflight,
    OpenForm,
    Title,
    Access,
    Tag,
    Level,
    Schedule,
    Body,
    Validate,
    InspectionReadback,
    SubmitAttempt,
    Receipt,
    Settlement,
}

impl BoostyStage {
    pub fn key(self) -> &'static str {
        match self {
            Self::QueueAdmission => "queue_admission",
            Self::ProfileLaunch => "profile_launch",
            Self::Claim => "claim",
            Self::Payload => "payload",
            Self::Preflight => "preflight",
            Self::OpenForm => "open_form",
            Self::Title => "title",
            Self::Access => "access",
            Self::Tag => "tag",
            Self::Level => "level",
            Self::Schedule => "schedule",
            Self::Body => "body",
            Self::Validate => "validate",
            Self::InspectionReadback => "inspection_readback",
            Self::SubmitAttempt => "submit_attempt",
            Self::Receipt => "receipt",
            Self::Settlement => "settlement",
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum BoostyStagePhase {
    Started,
    Succeeded,
    Failed,
}

impl BoostyStagePhase {
    pub fn key(self) -> &'static str {
        match self {
            Self::Started => "started",
            Self::Succeeded => "succeeded",
            Self::Failed => "failed",
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct BoostyTrace {
    pub post_id: Option<i64>,
    pub stage: BoostyStage,
    pub phase: BoostyStagePhase,
}

/// Local wall clock must use the same calendar timezone as the browser.
/// Trace callbacks are synchronous observation only and must not panic.
pub trait Control {
    fn stopped(&self) -> bool;
    fn local_now(&self) -> NaiveDateTime;

    fn trace(&self, _event: BoostyTrace) {}

    /// Real workspace controls verify the browser's local clock and offset.
    /// Recorded adapters intentionally keep their synthetic calendar.
    fn verify_browser_clock(&self, _epoch_ms: i64, _offset_minutes: i64) -> BrowserResult<()> {
        Ok(())
    }
}

/// Instrument the exact result boundary, without changing its error, retry,
/// cancellation, or durable settlement semantics.
pub(super) fn trace_step<T, E>(
    control: &dyn Control,
    post_id: Option<i64>,
    stage: BoostyStage,
    action: impl FnOnce() -> Result<T, E>,
) -> Result<T, E> {
    let report = |phase| {
        control.trace(BoostyTrace {
            post_id,
            stage,
            phase,
        })
    };
    report(BoostyStagePhase::Started);
    let result = action();
    report(if result.is_ok() {
        BoostyStagePhase::Succeeded
    } else {
        BoostyStagePhase::Failed
    });
    result
}

/// Dedicated, account-bound synchronous browser worker. No hidden submit,
/// paid transactions, automatic retries or navigation to arbitrary hosts.
/// Errors must not include credentials or chapter payloads.
pub trait BoostyPage {
    fn open_form(&mut self, creator: &str) -> BrowserResult<FormIdentity>;
    fn title_limit(&mut self) -> BrowserResult<Option<usize>>;
    /// Return the settled value read from the actual title control.
    fn set_title(&mut self, title: &str) -> BrowserResult<String>;
    fn set_access(&mut self, access: Access) -> BrowserResult<()>;
    fn set_tag(&mut self, tag: &str) -> BrowserResult<()>;
    fn set_level(&mut self, level: &str) -> BrowserResult<()>;
    fn set_schedule(&mut self, target: NaiveDateTime) -> BrowserResult<()>;
    /// Preserve empty paragraph blocks and stop between insertions.
    fn set_body(&mut self, lines: &[String], control: &dyn Control) -> BrowserResult<()>;
    fn snapshot(&mut self) -> BrowserResult<FormSnapshot>;
    /// Exactly one submit attempt. Any error is potentially a remote write.
    fn submit(&mut self) -> BrowserResult<()>;
    /// Bounded wait for a new permalink, post title and actual scheduled date.
    /// Missing evidence or an alert must return an error.
    fn receipt(&mut self) -> BrowserResult<Receipt>;
}
