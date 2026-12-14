//! Offline release admission and isolated installed-generation lifecycle.
mod installed;

pub use super::offline_release::verify_offline_release;
pub use installed::{finalize_checkpointed_fixture, run_checkpointed_fixture, run_installed_lab};

#[cfg(test)]
pub(super) use super::offline_release::read_offline_package;
