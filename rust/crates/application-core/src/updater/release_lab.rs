//! Offline release admission and isolated installed-generation lifecycle.
mod installed;

pub use installed::run_installed_lab;

#[cfg(test)]
pub(super) use super::offline_release::read_offline_package;
