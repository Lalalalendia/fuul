//! Boosty publication payload and pure browser form contracts.
mod access;
mod block;
mod form;
mod manager;
mod plan;
mod ranges;
mod snapshot;

pub use access::AccessMode;
pub use block::{build_block, ChapterBlock};
pub use form::{canonical_url, editor_lines_match, fit_title, normalized_lines, tag};
pub use manager::{future_schedule, normalize_schedule};
pub use plan::{build_plan, PlanSettings, PlannedPost};
pub use ranges::{compact_chapter_ranges, next_unplanned_chapter_run};
pub use snapshot::rulate_ready_chapters;
