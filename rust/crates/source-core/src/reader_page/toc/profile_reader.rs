//! Shared data-driven fallback for legacy profiles. No network or storage I/O.
mod banxia;
mod registry;
mod route;
mod shuba;
mod snapshot;
mod sudugu;
pub use banxia::{banxia_catalog, banxia_chapter};
pub use registry::{profile, Profile, PROFILES};
pub use route::ProfileBook;
pub use shuba::ShubaCatalog;
pub use snapshot::{catalog, continuation, parse_body};
pub use sudugu::SuduguCatalog;

#[cfg(test)]
mod tests;
