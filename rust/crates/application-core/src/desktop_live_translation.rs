//! Explicit live Gemini pilot, confined to a disposable profile copy.
//! No fallback to a synthetic response and no automatic second submission.
mod config;
mod execution;
mod guard;
mod missing;
mod plan;
mod recovery;
mod repair;
mod session_setup;

pub use config::key_review;
pub use plan::Plan;
pub use recovery::{
    recover_completed, replay_retained_missing, review_retained_coverage, RecoveryScope,
};

pub use repair::{finish_missing, submit_missing, RepairApproval};

#[cfg(test)]
mod tests;
