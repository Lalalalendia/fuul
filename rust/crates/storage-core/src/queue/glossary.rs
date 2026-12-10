//! Original two-phase glossary queue. Evidence and canonical decisions
//! are settled atomically with the owned task. No provider I/O.
mod checkpoint;
mod discovery;
mod history;
mod ownership;
mod phase;
mod project_export;
mod selection;
mod session;
mod source;

pub use history::CanonizationReply;
pub use project_export::GlossaryExport;
pub use selection::DiscoveryReply;
pub use source::DiscoverySource;

#[cfg(test)]
mod tests;
