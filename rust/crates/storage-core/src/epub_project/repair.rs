//! Project-local verified repair promotion. No Rulate/Boosty network I/O.
//! Require exclusive project ownership, existing mapping and exact old bytes.
use super::paths::{self, Target};
use crate::{quality_store::QualityStore, settings_io, Result};
use fuul_source_core::{epub_batch::BatchGlossary, epub_import};
use serde_json::{json, Value};
use std::path::Path;

pub struct RepairPublication<'a> {
    pub project: &'a Path,
    pub output_directory: &'a Path,
    pub epub: &'a str,
    pub candidate_id: i64,
    pub now: f64,
}

fn field<'a>(row: &'a Value, key: &str) -> Result<&'a str> {
    row[key]
        .as_str()
        .filter(|v| !v.is_empty())
        .ok_or_else(|| format!("missing {key}").into())
}

fn check_file(target: &Target, map: &Value, draft: &Value, candidate: &Value) -> Result<()> {
    let path = field(draft, "original_path")?;
    let suffix = field(draft, "version_suffix")?;
    if map[path][suffix] != target.relative {
        return Err("repair requires unchanged existing project map".into());
    }
    let previous = paths::same_output(&target.output, field(draft, "translated_content")?)?;
    let next = paths::same_output(&target.output, field(candidate, "candidate_content")?)?;
    if !previous && !(next && candidate["verification_status"] == "accepted") {
        return Err("repair target differs from registered draft or accepted replay".into());
    }
    Ok(())
}

fn load(store: &QualityStore, id: i64) -> Result<(Value, Value)> {
    let candidate = store
        .repair_candidate(id)?
        .ok_or("missing repair candidate")?;
    let revision = candidate["draft_revision_id"]
        .as_i64()
        .ok_or("missing draft revision")?;
    let draft = store.revision(revision)?.ok_or("missing draft revision")?;
    Ok((candidate, draft))
}

/// The SQLite commit precedes the atomic file write. Both resources are
/// guarded by the original project-map lock; a replay checks lineage and
/// accepts only the exact old or already installed final bytes.
pub fn promote(input: RepairPublication<'_>, context: &BatchGlossary<'_>) -> Result<Value> {
    let mut store = QualityStore::open(input.project)?;
    let (candidate, draft) = load(&store, input.candidate_id)?;
    let chapter = field(&draft, "original_path")?;
    let suffix = field(&draft, "version_suffix")?;
    let target = Target::new(
        input.project,
        input.output_directory,
        input.epub,
        chapter,
        suffix,
    )?;
    let _lock = settings_io::lock(&target.map)?;
    let map = paths::read_map(&target.map)?;
    if epub_import::read_original_chapter(Path::new(input.epub), chapter)?
        != field(&draft, "source_content")?
    {
        return Err("original EPUB changed before repair promotion".into());
    }
    check_file(&target, &map, &draft, &candidate)?;
    let mut result = store.promote_repair(&candidate, context, input.now)?;
    let html = field(&candidate, "candidate_content")?;
    if !paths::same_output(&target.output, html)? {
        settings_io::write_bytes(&target.output, html.as_bytes())?;
    }
    // The existing map is already exact, never rewrite unrelated entries.
    result["status"] = json!("QUALITY_VERIFIED");
    result["relative_path"] = json!(target.relative);
    Ok(result)
}

#[cfg(test)]
mod tests;
