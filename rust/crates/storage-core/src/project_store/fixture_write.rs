//! Candidate write authority for explicitly disposable, isolated profiles only.
mod boosty_plan;
mod catalog_account;
mod catalog_binding;
mod catalog_selection;
mod catalog_source;
mod collection;
mod erolate_write;
mod exchange;
pub mod local_file;
mod monitor_write;
mod project_controls;
mod project_deletion;
mod publication_lab;
mod quality;
mod registry;
mod session;
mod startup;
mod translation;

pub use session::FixtureWriteSession;
pub use translation::{ChapterIdentity, TranslationSource};
