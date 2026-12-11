//! Chromium infrastructure for dedicated desktop browser workers.
//! A trusted, explicitly selected ChromeDriver executable is required.
mod driver;
mod manual;
mod profile;
mod webdriver;

pub use driver::{BrowserConfig, BrowserSession};
pub use manual::ManualLease;
pub(crate) use profile::initialize_new_profile;
pub use profile::shared_profile;
pub use webdriver::WebDriver;

#[cfg(test)]
mod smoke;
