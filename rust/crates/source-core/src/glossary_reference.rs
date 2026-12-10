//! Reference glossary for the original canonizer's fixed 94%, no-Jieba profile.
//! Keep fuzzy reference candidates separate from strict translation authority.
mod alphabet;
mod filter;
mod format;
mod similarity;

pub use format::format_reference;
