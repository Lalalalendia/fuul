//! Candidate write authority for explicitly disposable, isolated profiles only.
mod quality;
mod session;
mod translation;

pub use session::FixtureWriteSession;
pub use translation::{ChapterIdentity, TranslationSource};
