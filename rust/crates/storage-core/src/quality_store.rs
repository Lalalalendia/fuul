//! Project-local quality database using the original Python current schema.
//! The caller owns an offline project; no automatic older-schema migration.
mod base;
mod documents;
mod edges;
mod findings;
mod repair_candidates;
mod revisions;
mod schema;

pub use base::QualityStore;
pub use documents::{document_id, SourceSnapshot};
pub use repair_candidates::{RepairDraft, RepairVerification};
pub use revisions::{AuditSnapshot, Revision};

#[cfg(test)]
mod tests;
