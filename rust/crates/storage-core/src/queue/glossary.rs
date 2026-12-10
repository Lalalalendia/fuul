//! Original two-phase glossary queue. Evidence and canonical decisions
//! are settled atomically with the owned task. No provider I/O.
mod discovery;
mod history;
mod ownership;
mod phase;
mod source;

pub use discovery::DiscoveryReply;
pub use history::CanonizationReply;
pub use source::DiscoverySource;

#[cfg(test)]
mod tests;
