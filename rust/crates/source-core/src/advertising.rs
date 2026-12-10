//! Pure internal-book advertisement policy and deterministic original HTML.
mod policy;
mod random;
mod render;

pub use render::{build, looks_like_ad, MARKER};

pub use policy::{flag, pool_reason, title};
