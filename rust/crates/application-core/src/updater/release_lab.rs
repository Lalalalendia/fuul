//! Offline release admission and isolated installed-generation lifecycle.
mod installed;
mod offline;

pub use installed::run_installed_lab;
pub use offline::verify_offline_release;

#[cfg(test)]
pub(super) use offline::read_offline_package;
