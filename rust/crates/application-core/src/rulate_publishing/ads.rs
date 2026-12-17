//! One-chapter internal advertising maintenance using the original fragment editor.
mod dom;
mod editor;
mod erolate_apply;
mod erolate_fragment;
mod maintenance;
pub(super) mod publication;
mod runner;

pub use erolate_apply::{apply_erolate, reconcile_erolate};
pub use maintenance::maintain;
pub use runner::apply_ad;
