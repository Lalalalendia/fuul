//! Rulate visual publishing protocol and journaled queue.
//! A platform-specific browser adapter must supply the page contract.
pub mod ads;
pub mod batch;
mod browser;
mod flow;
mod preflight;
pub mod recovery;
mod reupload;
mod review;
mod runner;
pub mod sync;
mod upload;
mod webdriver;

pub use browser::{Command, RulatePage};
pub use reupload::{reupload, ReuploadPolicy};
pub use review::publish_reviewed;
pub use runner::{publish, PublishClock, PublishPolicy};
pub use webdriver::dom::authenticated_account;
pub use webdriver::RulateBrowser;

#[cfg(test)]
mod tests;

#[cfg(test)]
mod playwright_fixture_tests;
