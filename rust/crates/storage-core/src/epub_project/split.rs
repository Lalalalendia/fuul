//! Never trust caller-supplied split provenance: recompute from the
//! original and queue-owned checkpoint while the publication lock is held.
use crate::{quality_store::SourceSnapshot, Result};
use fuul_source_core::chapter_split::Scope;
use serde_json::Value;

pub(super) fn verified(
    source: &str,
    chapter: &str,
    review: &Value,
    checkpoint: &Value,
    snapshot: &SourceSnapshot,
) -> Result<Vec<Value>> {
    let scope = Scope::from_checkpoint(
        source,
        chapter,
        &snapshot.document_id,
        &snapshot.units,
        checkpoint,
    )?;
    let result = scope
        .review(source, checkpoint)?
        .ok_or("unfinished split chapter")?;
    if result["html"] != review["html"] {
        return Err("split final XHTML does not match owned coverage".into());
    }
    Ok(result["provenance"]
        .as_array()
        .ok_or("missing split provenance")?
        .clone())
}
