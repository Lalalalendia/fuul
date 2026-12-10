//! Chapter-context provider protocol. Evidence, identities and response
//! normalization are pure; persistence and paid execution remain outside.
mod documents;
mod prompt;
mod response;
mod salvage;
mod terms;

pub use documents::{documents, predecessor_anchor};
pub use prompt::build_prompt;
pub use response::{decode_response, validate_response};
pub use terms::normalize_terms;

#[cfg(test)]
mod tests;
