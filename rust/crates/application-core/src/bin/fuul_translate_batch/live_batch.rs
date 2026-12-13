//! Separate live execution and local-only recovery adapters.
#[path = "live_batch/execute.rs"]
mod execute;
#[path = "live_batch/manifest.rs"]
mod manifest;
#[path = "live_batch/recovery.rs"]
mod recovery;

pub(super) use execute::run;
pub(super) use recovery::{recover, repair_replay, repair_review};
