//! Chromium infrastructure for dedicated desktop browser workers.
//! A trusted, explicitly selected ChromeDriver executable is required.
mod driver;
mod manual;
mod playwright_candidate;
mod profile;
mod webdriver;

pub use driver::{BrowserConfig, BrowserSession};
pub use manual::ManualLease;
pub use playwright_candidate::{
    collect_guarded_fixture_source, collect_guarded_fixture_source_controlled, read_public_chapter,
    CandidateWorker, ChapterRead, FixtureCollectionRequest, SourceLayout,
};
pub(crate) use profile::initialize_new_profile;
pub use profile::shared_profile;
pub use webdriver::WebDriver;

#[cfg(test)]
mod smoke;
