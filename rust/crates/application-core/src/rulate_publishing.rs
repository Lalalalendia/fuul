//! Rulate visual publishing protocol and journaled queue.
//! A platform-specific browser adapter must supply the page contract.
mod browser;
mod flow;
mod runner;
mod upload;

pub use browser::{Command, RulatePage};
pub use runner::{publish, PublishClock, PublishPolicy};

#[cfg(test)]
mod tests;
