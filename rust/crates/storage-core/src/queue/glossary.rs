//! Original two-phase glossary queue. Evidence and canonical decisions
//! are settled atomically with the owned task. No provider I/O.
mod discovery;
mod history;
mod ownership;
mod phase;
mod selection;
mod source;

pub use history::CanonizationReply;
pub use selection::DiscoveryReply;
pub use source::DiscoverySource;

#[cfg(test)]
mod tests;
