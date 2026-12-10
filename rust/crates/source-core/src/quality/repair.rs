//! Frozen targeted semantic repair protocol. Only local candidates; no
//! automatic publication, provider calls or quality-status promotion.
mod dom;
mod plan;
mod protocol;

pub use dom::{apply_replacements, updated_provenance};
pub use plan::{after_verification, build_plan, plan_from_payload};
pub use protocol::{
    build_verification, parse_replacements, parse_verification, repair_prompt, verification_prompt,
};
