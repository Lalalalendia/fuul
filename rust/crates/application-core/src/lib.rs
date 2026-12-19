//! Session-owned Gemini attempt executor. A worker leases a key across tasks;
//! this layer owns the request gates, never hidden retries or chapter writes.
mod admission;
pub mod ai_studio_web;
pub mod boosty_publishing;
pub mod browser_runtime;
mod chapter_finalize;
mod chapter_primary;
mod chapter_publish;
mod chapter_residual;
pub mod context_worker;
pub mod database_translation;
mod debt_dispatch;
pub mod desktop;
pub mod desktop_job_wire;
pub mod desktop_key_review;
pub mod desktop_live_translation;
pub mod erolate_catalog;
mod executor;
pub mod glossary_worker;
mod key_admission;
pub mod linked_network_apply;
pub mod linked_network_browser;
mod model_state;
mod policy;
pub mod public_source_collection;
mod quota;
pub mod raw_text_worker;
pub mod recovery_policy;
pub mod rulate_publishing;
pub mod semantic_audit;
mod session;
pub mod session_runtime;
mod session_settings;
pub mod targeted_repair;
mod types;
pub mod updater;
pub mod worker_dispatch;
mod worker_effects;
pub mod worker_lifecycle;
pub mod worker_policy;

pub use chapter_finalize::{finalize_deferred_chapter, LocalChapter};
pub use chapter_primary::{
    emergency::EmergencyChapter, split::SplitChapter, BatchChapter, PrimaryChapter,
};
pub use chapter_publish::{publish_deferred_chapter, PublishChapter};
pub use debt_dispatch::{DebtDispatch, DebtReport};
pub use session::{KeyLease, Session};
pub use types::{Error, Execution, Request};

#[cfg(test)]
mod tests;
