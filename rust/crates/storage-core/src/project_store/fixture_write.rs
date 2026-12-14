//! Candidate write authority for explicitly disposable, isolated profiles only.
mod collection;
pub mod local_file;
mod project_controls;
mod publication_lab;
mod quality;
mod registry;
mod session;
mod translation;

pub use session::FixtureWriteSession;
pub use translation::{ChapterIdentity, TranslationSource};
