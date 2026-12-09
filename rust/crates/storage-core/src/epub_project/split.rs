//! Never trust caller-supplied split provenance: recompute from the
//! original and queue-owned checkpoint while the publication lock is held.
use super::ProjectChapter;
use crate::{quality_store::SourceSnapshot,Result};
use fuul_source_core::chapter_split::Scope;
use serde_json::Value;

pub(super) fn verified(input: &ProjectChapter<'_>, checkpoint: &Value, snapshot: &SourceSnapshot) -> Result<Vec<Value>> {
    let scope = Scope::from_checkpoint(input.source,input.chapter,&snapshot.document_id,&snapshot.units,checkpoint)?;
    let result = scope.review(input.source,checkpoint)?.ok_or("unfinished split chapter")?;
    if result["html"] != input.review["html"] {
        return Err("split final XHTML does not match owned coverage".into());
    }
    Ok(result["provenance"].as_array().ok_or("missing split provenance")?.clone())
}
