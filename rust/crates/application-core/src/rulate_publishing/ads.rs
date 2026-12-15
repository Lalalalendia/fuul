//! One-chapter internal advertising maintenance using the original fragment editor.
mod dom;
mod editor;
mod maintenance;
pub(super) mod publication;
mod runner;

pub use maintenance::maintain;
pub use runner::apply_ad;
