//! Leaf contracts shared by admission, policy and the application executor.
use fuul_provider_core::transport::{Attempt, Cancellation};
use serde_json::Value;

#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    InvalidConfiguration,
    InvalidEnvelope,
    Cancelled,
    Draining,
    Budget { remaining: i64, required: i64 },
    Storage,
    Admission,
    Transport,
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{self:?}")
    }
}

impl std::error::Error for Error {}

pub(crate) type Result<T> = std::result::Result<T, Error>;

#[derive(Clone, Copy)]
pub struct Request<'a> {
    pub model_id: &'a str,
    pub settings: &'a Value,
    pub role: &'a str,
    pub cancel: &'a Cancellation,
    pub drain: &'a Cancellation,
}

impl Request<'_> {
    pub(crate) fn allowed(self) -> Result<()> {
        if self.cancel.is_cancelled() {
            Err(Error::Cancelled)
        } else if self.drain.is_cancelled() {
            Err(Error::Draining)
        } else {
            Ok(())
        }
    }
}

pub struct Execution {
    /// Effective model selected before all quota and scheduler admissions.
    pub model_id: String,
    pub attempt: Attempt,
    /// None means no persistent write was needed; false preserves the result
    /// while reporting a settings write failure to the application owner.
    pub key_status_saved: Option<bool>,
    pub remaining_before: Option<i64>,
    pub remaining_after: Option<i64>,
}
