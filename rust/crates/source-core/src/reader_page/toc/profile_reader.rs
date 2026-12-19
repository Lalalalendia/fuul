//! Shared data-driven fallback for legacy profiles. No network or storage I/O.
mod registry;
mod route;
mod snapshot;
pub use registry::{profile, Profile, PROFILES};
pub use route::ProfileBook;
pub use snapshot::{catalog, continuation, parse_body};

#[cfg(test)]
mod tests;
