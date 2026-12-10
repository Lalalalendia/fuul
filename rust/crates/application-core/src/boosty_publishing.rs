//! Journaled Boosty submission protocol; site DOM adapter is a separate boundary.
mod form;
mod native;
mod page;
mod profile;
mod runner;

pub use native::{BoostyBrowser, BoostyDomEvidence, BoostyForm, TagResult};
pub use form::prepare_only;
pub use page::{Access, BoostyPage, Control, FormIdentity, FormSnapshot, Receipt};
pub use profile::{BoostyBrowserConfig, BoostyProfile};
pub use runner::{publish_one, PublishResult};

#[cfg(test)]
mod tests;
