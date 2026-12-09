//! Offline DOM-safe splitting and resumable leaf state. No provider or
//! queue side effects. The caller retains the immutable original and
//! canonical source IDs, not a provider-owned parent/leaf universe.
mod boundary;
mod dom;
mod leaf;
mod tree;

pub use dom::{by_ratio, by_units, merge, Split};
pub use tree::{build, pending, record, restore, ready, PlanInput};

#[cfg(test)]
mod tests;
