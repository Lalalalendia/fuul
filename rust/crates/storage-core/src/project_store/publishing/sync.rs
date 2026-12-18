//! Confirmed Rulate snapshots on the existing project database.
mod discovery;
mod metadata;
mod scope;
mod statistics;
mod texts;
mod toc;

pub use scope::SyncScope;
pub use statistics::DailyStat;
pub use texts::{TextObservation, TextTarget};

#[cfg(test)]
mod tests;
