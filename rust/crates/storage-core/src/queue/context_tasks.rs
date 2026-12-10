//! Owned chapter-context tasks; provider responses cannot write project state directly.
mod cache;
mod capture;
mod enrichment;
mod session;
mod settle;

pub use cache::load_chapter_context;
pub use capture::{ContextBatch, ContextRules};
