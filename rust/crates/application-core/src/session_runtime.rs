//! Bounded session worker runtime. Explicit driver, no hidden provider calls.
mod context;
mod control;
mod glossary;
mod manager;
mod project;
mod raw_text;
mod snapshot;
mod worker;

pub use context::ContextSettings;
pub use control::SessionControl;
pub use glossary::{GlossaryProject, GlossarySettings};
pub use manager::SessionRuntime;
pub use project::config::ProjectSettings;
pub use raw_text::RawTextSettings;
pub use snapshot::RuntimeConfig;
pub use worker::{WorkerContext, WorkerDriver, WorkerExit};
