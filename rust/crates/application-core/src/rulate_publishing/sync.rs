//! Read-only Rulate collection through the account-bound browser contract.
mod access;
mod collect;
mod fragments;
mod snapshot;

pub use collect::{sync_texts, TextSyncPolicy};
pub use snapshot::{read_toc, sync_toc};
