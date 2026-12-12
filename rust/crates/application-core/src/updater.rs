//! M10: signed update discovery and bounded staging, inactive release channel.
//! No production installer, process shutdown, or update application yet.
mod archive;
mod bridge;
mod controller;
mod manifest;
mod offline_release;
mod release_lab;
mod transaction;
mod transport;
mod tree;
mod trust;

pub use archive::{stage, StagedUpdate};
pub use bridge::run_desktop_bridge;
pub use controller::{UpdateController, UpdateStatus};
pub use manifest::{Platform, Version};
pub use offline_release::verify_offline_release;
pub use release_lab::run_installed_lab;
pub use transaction::{FixtureInstall, Recovery};
pub use transport::{check, download};
pub use trust::{VerifiedOffer, VerifiedPackage};

/// Provision a dedicated FUUL publisher key in a reviewed release ceremony.
/// Do not import Akula's key or accept keys from remote manifests.
pub const fn channel_ready() -> bool {
    trust::PUBLISHER_KEY.is_some() && Platform::native().is_some()
}

#[cfg(test)]
mod tests;
