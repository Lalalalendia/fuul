//! Leaf request, captured phase and prepared settings contracts.
use crate::types::Request;
use fuul_storage_core::queue::glossary::DiscoverySource;
use serde_json::Value;

pub struct GlossaryRequest<'a> {
    pub task: &'a str,
    pub worker: &'a str,
    pub request: Request<'a>,
    pub prompt_settings: &'a Value,
    pub use_system_instruction: bool,
    pub force_accept: bool,
    pub canonization_batch_size: i64,
    /// The original filter/formatter is a caller-owned boundary, not a
    /// substitute exact-only matcher. Required for nonempty canonization.
    pub canonization_context: Option<CanonizationContext<'a>>,
}

#[derive(Clone, Copy)]
pub struct CanonizationContext<'a> {
    pub formatted: &'a str,
    pub filtered_count: usize,
}

pub(super) enum Phase {
    Discovery {
        source: DiscoverySource,
        initial: Vec<Value>,
        non_terms: Vec<Value>,
        mode: String,
        batch_size: i64,
    },
    Canonization {
        force: bool,
    },
}

pub(super) struct Prepared {
    pub(super) phase: Phase,
    pub(super) settings: Option<Value>,
}
