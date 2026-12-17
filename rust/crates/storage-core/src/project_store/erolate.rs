//! Local Erolate ledger, compatible with the frozen Python schema.
//! No browser, publication, or remote authentication authority.
mod erolate_actions;
mod erolate_auto;
mod erolate_request;
mod erolate_schema;
mod erolate_view;

pub(super) use erolate_actions::apply;
pub use erolate_auto::preview;
pub use erolate_request::{CatalogBook, Request};
pub use erolate_view::status;
