//! Pure internal-book advertisement policy and deterministic original HTML.
mod erolate_notice;
mod policy;
mod random;
mod render;

pub use erolate_notice::{build_notice, EROLATE_MARKER};
pub use render::{build, looks_like_ad, MARKER};

pub use policy::{flag, pool_reason, title};
