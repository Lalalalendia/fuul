//! Confirmed Rulate snapshots on the existing project database.
mod discovery;
mod metadata;
mod scope;
mod texts;
mod toc;

pub use scope::SyncScope;
pub use texts::{TextObservation, TextTarget};

#[cfg(test)]
mod tests;
