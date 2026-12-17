//! M10: signed update discovery and bounded staging, inactive release channel.
//! No production installer, process shutdown, or update application yet.
mod archive;
mod bridge;
mod controller;
mod manifest;
mod offline_release;
mod portable;
mod release_lab;
mod transaction;
mod transport;
mod tree;
mod trust;

pub use archive::{stage, StagedUpdate};
pub use bridge::run_desktop_bridge;
pub use controller::{UpdateController, UpdateStatus};
pub use manifest::{Platform, Version};
pub use portable::prepared_launch;
pub use release_lab::{
    finalize_checkpointed_fixture, run_checkpointed_fixture, run_confirmed_fixture_session,
    run_installed_lab, verify_offline_release,
};
pub use transaction::{FixtureInstall, Recovery};
pub use transport::{check, download};
pub use trust::{VerifiedOffer, VerifiedPackage};

/// A reviewed publisher pin is not itself an activation decision.
/// Keep network update authority closed until the installed path is accepted.
pub const fn channel_ready() -> bool {
    trust::channel_ready()
}

#[cfg(test)]
mod tests;
