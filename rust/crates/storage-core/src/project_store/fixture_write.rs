//! Candidate write authority for explicitly disposable, isolated profiles only.
mod boosty_plan;
mod collection;
mod exchange;
pub mod local_file;
mod project_controls;
mod publication_lab;
mod quality;
mod registry;
mod session;
mod source_monitor;
mod startup;
mod translation;

pub use session::FixtureWriteSession;
pub use translation::{ChapterIdentity, TranslationSource};
