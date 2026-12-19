//! Read-only Rulate collection through the account-bound browser contract.
mod access;
mod collect;
mod discovery;
mod fragments;
mod snapshot;

pub use collect::{sync_texts, TextSyncPolicy};
pub use discovery::discover_source;
pub use snapshot::{read_toc, sync_toc};
