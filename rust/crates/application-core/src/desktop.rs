//! M08 candidate: toolkit-independent main-window state and worker boundary.
mod casefold;
mod metrics;
mod projects;
mod reader;

pub use metrics::ProjectMetrics;

pub use projects::{LifecycleFilters, ProjectView};
pub use reader::AccountProjectLoader;
