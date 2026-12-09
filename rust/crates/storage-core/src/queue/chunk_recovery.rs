//! Local emergency-chunk coverage and debt planning, independent of IO
//! and provider retries. All prior repair rows remain as durable evidence.
use super::finalization::Finalization;
use crate::Result;
use fuul_source_core::{
    chapter_context::sha, chapter_pipeline, primary_debts, translation_coverage,
};
use serde_json::{json, Value};

pub(super) fn coverage(
    source: &str,
    chapter: &str,
    checkpoint: &Value,
) -> Result<translation_coverage::Coverage> {
    if checkpoint["mode"] != "coverage_v2" || checkpoint["source_hash"] != sha(source) {
        return Err("emergency checkpoint source mismatch".into());
    }
    let job = checkpoint["coverage"]["job_id"]
        .as_str()
        .ok_or("missing chunk job")?;
    if job != "j0" {
        return Err("unsupported emergency coverage job".into());
    }
    let prepared = chapter_pipeline::prepare(source, chapter, job)?;
    let atoms = prepared["atoms"].as_array().ok_or("missing chunk atoms")?;
    if atoms.is_empty() {
        return Err("empty emergency coverage".into());
    }
    let restored = translation_coverage::restore(&checkpoint["coverage"], atoms)?;
    translation_coverage::assert_scope(&restored, atoms)?;
    if translation_coverage::checkpoint(&restored) != checkpoint["coverage"] {
        return Err("noncanonical emergency coverage checkpoint".into());
    }
    Ok(restored)
}

fn unapplied(expected: &Finalization, checkpoint: &Value) -> Result<Vec<Value>> {
    let rows = expected.debts();
    let applied = checkpoint["_fuul_applied_debts"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or(&[]);
    if applied.iter().any(|id| {
        !rows
            .iter()
            .any(|row| row["debt_id"] == *id && row["status"] == "completed")
    }) {
        return Err("emergency applied repair evidence mismatch".into());
    }
    Ok(rows
        .iter()
        .filter(|row| !applied.contains(&row["debt_id"]))
        .map(|row| row["result"].clone())
        .collect())
}

fn repeated(expected: &Finalization, jobs: &[Value]) -> bool {
    jobs.iter().any(|job| {
        job["debt_kind"] == "completeness"
            && expected.debts().iter().any(|old| {
                old["kind"] == "completeness"
                    && old["payload"]["atom_ids"] == job["payload"]["atom_ids"]
            })
    })
}

pub(super) fn settle(expected: &Finalization, source: &str, glossary: &[Value]) -> Result<Value> {
    let payload = expected.payload();
    let chapter = payload[2].as_str().ok_or("missing chapter path")?;
    let prior = &payload[8]["recovery_checkpoint"];
    let rows = expected.debts();
    if rows.iter().any(|row| row["status"] == "failed") {
        return Ok(json!({"status":"RECOVERY_EXHAUSTED","reason":"terminal_chunk_debt"}));
    }
    if rows.iter().any(|row| row["status"] != "completed") {
        return Ok(json!({"status":"WAITING_DEBT"}));
    }
    let original = coverage(source, chapter, prior)?;
    let repairs = unapplied(expected, prior)?;
    let repaired = translation_coverage::apply_checked_repairs(&original, &repairs)?;
    let updated = translation_coverage::checkpoint(&repaired);
    let hash = sha(source);
    // The original emergency assembler has no canonical parent provenance.
    // The local document ID is used only for the temporary coverage review.
    let result = chapter_pipeline::finish_planned(
        source, chapter, "j0", &hash, &updated, 0, &hash, glossary,
    )?;
    let mut checkpoint = prior.clone();
    checkpoint["coverage"] = updated;
    checkpoint["_fuul_applied_debts"] = json!(rows
        .iter()
        .map(|row| row["debt_id"].clone())
        .collect::<Vec<_>>());
    if result["status"] == "READY_FOR_REVIEW" {
        return Ok(
            json!({"status":"CHUNK_COMPLETED","checkpoint":checkpoint,"html":result["html"]}),
        );
    }
    let namespace = format!("{}\0chunk-round:{}", expected.parent(), rows.len());
    let jobs = match primary_debts::materialize(&namespace, chapter, &result) {
        Ok(jobs) if !jobs.is_empty() => jobs,
        _ => return Ok(json!({"status":"NEEDS_RECOVERY_PLANNER"})),
    };
    if repeated(expected, &jobs)
        || !rows.is_empty() && prior["coverage"]["segments"] == checkpoint["coverage"]["segments"]
    {
        return Ok(
            json!({"status":"RECOVERY_EXHAUSTED","reason":"repeated_or_unchanged_chunk_scope"}),
        );
    }
    Ok(json!({"status":"DEFERRED","checkpoint":checkpoint,"jobs":jobs}))
}
