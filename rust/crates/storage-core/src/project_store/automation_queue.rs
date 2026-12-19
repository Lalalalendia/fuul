//! Native reviewed auto-mode queue, stored in the existing automation tables.
mod model;
mod preparation;
mod recovery;
mod review;
mod state;

pub use model::{BookSelection, QueueRequest};
pub use preparation::prepare_translation;
pub use recovery::require_no_retained_batch;
pub use review::{review_book, review_queue, BookReview};
pub use state::{active_queue, catalog, history, preview, read_status, resume, save, QueueState};
