//! Python-compatible in-memory translation queue and recovery snapshots.
mod batch;
mod checkpoint;
mod chunk_assembly;
mod chunk_recovery;
mod chunk_rows;
mod chunk_source;
mod chunk_worker;
pub mod context_tasks;
mod debt;
mod debt_claim;
mod debt_policy;
mod debt_scope;
mod emergency;
mod finalization;
mod fresh_retry;
pub mod glossary;
mod identity;
mod planning;
mod primary;
mod raw_text;
mod recovery_view;
pub mod repair_tasks;
mod residual;
mod schema;
mod snapshots;
mod split;
mod state;
pub mod tasks;
pub mod translation_preflight;

pub use checkpoint::Checkpoint;
pub use chunk_assembly::AssemblyTarget;
pub use chunk_rows::ChunkSet;
pub use chunk_source::emergency_source;
pub use finalization::Finalization;
pub use identity::{epub_signature, BatchSource};
pub use planning::SeedReport;
pub use state::{Claim, Queue, Requeue};

#[cfg(test)]
mod emergency_tests;
#[cfg(test)]
mod tests;
