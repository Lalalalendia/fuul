//! Leaf glossary session configuration.
pub use fuul_storage_core::project_store::GlossaryProject;
use serde_json::Value;
use std::time::Duration;

pub struct GlossarySettings {
    pub model_id: String,
    pub request: Value,
    pub prompt_settings: Value,
    pub use_system_instruction: bool,
    pub force_accept: bool,
    pub canonization_batch_size: i64,
    pub allow_provider: bool,
    pub retry_delay: Duration,
    pub max_transient_retries: u32,
}
