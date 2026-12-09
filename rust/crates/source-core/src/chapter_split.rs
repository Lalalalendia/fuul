//! Offline DOM-safe splitting and resumable leaf state. No provider or
//! queue side effects. The caller retains the immutable original and
//! canonical source IDs, not a provider-owned parent/leaf universe.
mod authority;
mod boundary;
mod dom;
mod leaf;
mod settle;
mod tree;

pub use authority::Scope;
pub use settle::settle;
pub use dom::{by_ratio, by_units, merge, Split};
pub use tree::{build, next, pending, ready, record, restore, save_paid, PlanInput};

#[cfg(test)]
mod tests;
