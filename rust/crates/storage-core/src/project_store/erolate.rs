//! Local Erolate ledger, compatible with the frozen Python schema.
//! No browser, publication, or remote authentication authority.
mod erolate_actions;
mod erolate_ad_plan;
mod erolate_ad_receipt;
mod erolate_ad_review;
mod erolate_ad_targets;
mod erolate_ad_write;
mod erolate_auto;
mod erolate_request;
mod erolate_schema;
mod erolate_sync_state;
mod erolate_view;

pub(super) use erolate_actions::apply;
pub(super) use erolate_ad_receipt::committed_intent;
pub use erolate_ad_review::ad_preview;
pub(super) use erolate_ad_review::review_scoped;
pub use erolate_ad_targets::{MAX_AD_PROJECTS, MAX_AD_TASKS};
pub use erolate_ad_write::AdWrite;
pub use erolate_auto::preview;
pub use erolate_request::{CatalogBook, Request};
pub(super) use erolate_sync_state::settle;
pub use erolate_sync_state::sync_review;
pub use erolate_view::status;
