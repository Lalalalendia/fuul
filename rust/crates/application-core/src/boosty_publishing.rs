//! Journaled Boosty submission protocol; site DOM adapter is a separate boundary.
mod form;
mod page;
mod runner;

pub use page::{Access, BoostyPage, Control, FormIdentity, FormSnapshot, Receipt};
pub use runner::{publish_one, PublishResult};

#[cfg(test)]
mod tests;
