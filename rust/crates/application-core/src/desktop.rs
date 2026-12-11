//! M08 candidate: toolkit-independent main-window state and worker boundary.
mod projects;
mod reader;

pub use projects::{LifecycleFilters, ProjectView};
pub use reader::AccountProjectLoader;
