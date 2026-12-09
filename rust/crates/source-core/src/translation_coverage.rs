//! Stable coverage API. Immutable ownership, wire parsing and repair are separate.
pub use crate::coverage_checkpoint::{assert_scope, checkpoint, rebind, restore};
pub use crate::coverage_model::Coverage;
pub use crate::coverage_provenance::{normalize_provenance, provenance};
pub use crate::coverage_repair::{apply_checked_repairs, apply_repairs, mark, missing_debts};
pub use crate::coverage_response::{multi, reconcile};
