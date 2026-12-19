//! Journaled Boosty submission protocol; site DOM adapter is a separate boundary.
mod controller;
mod form;
mod native;
mod onboarding;
mod page;
mod profile;
mod runner;
mod worker;

pub use controller::{
    prepare_saved_form, run_boosty_queue, run_boosty_reviewed_queue, sync_boosty_levels,
    BoostyQueueEvent, BoostyQueueReport, BoostyQueueSelection, BoostyQueueStop, BoostyRunControl,
    BoostyStopSignal, PreparedBoostyForm,
};
pub use form::prepare_only;
pub use native::{BoostyBrowser, BoostyDomEvidence, BoostyForm, TagResult};
pub use onboarding::{create_boosty_profile, replace_boosty_profile};
pub use page::{
    Access, BoostyPage, BoostyStage, BoostyStagePhase, BoostyTrace, Control, FormIdentity,
    FormSnapshot, Receipt,
};
pub use profile::{BoostyBrowserConfig, BoostyProfile};
pub use runner::{publish_one, PublishResult};
pub use worker::{
    BoostyOperation, BoostyVisibleEnd, BoostyWorker, BoostyWorkerEvent, BoostyWorkerOutcome,
    BoostyWorkerRequest,
};

#[cfg(test)]
mod tests;

#[cfg(test)]
mod playwright_fixture_tests;
