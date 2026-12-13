//! Strict missing-only pilot. The original general debt planner remains intact.
use crate::chapter_finalize::{build_review, LocalChapter};
use fuul_source_core::{debt_response, epub_import, request_budget};
use fuul_storage_core::{quality_store::document_id, queue::Queue, Result};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::{collections::BTreeSet, fs, path::Path};

const WORKER: &str = "strict-missing-repair";
const MAX_JOBS: usize = 24;
const MAX_SOURCE: i64 = 12000;
const MAX_OUTPUT: i64 = 18000;
const MAX_ATOMS: usize = 80;

fn atom_ids(value: &Value) -> Result<BTreeSet<String>> {
    let values = value.as_array().ok_or("missing repair atom IDs")?;
    let mut ids = BTreeSet::new();
    for value in values {
        let id = value
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("invalid atom ID")?;
        if !ids.insert(id.to_owned()) {
            return Err("duplicate repair atom ID".into());
        }
    }
    Ok(ids)
}

fn strict_items(
    rows: &[Value],
    parent: &str,
    missing: &BTreeSet<String>,
) -> Result<Option<Vec<Value>>> {
    let mut used = BTreeSet::new();
    let mut items = Vec::new();
    for row in rows {
        let payload = &row["payload"];
        let ids = atom_ids(&payload["atom_ids"])?;
        if row["parent_task_id"] != parent
            || row["debt_kind"] != "missing"
            || payload["current_translation"].as_str() != Some("")
            || payload["editable_window_expanded"] == true
            || payload["missing_window_expanded"] == true
            || ids.is_empty()
            || ids
                .iter()
                .any(|id| !missing.contains(id) || !used.insert(id.clone()))
        {
            return Ok(None);
        }
        // Fixed age for a reproducible reviewed pack; source scope is still validated.
        items.push(request_budget::debt_item(row, 0.0)?);
    }
    Ok((used == *missing).then_some(items))
}

pub(super) fn prepare(
    queue: &Queue,
    review: &Value,
    parent: &str,
    now: f64,
) -> Result<Option<Value>> {
    if review["status"] != "DEFERRED" {
        return Ok(None);
    }
    let missing = atom_ids(&review["missing_atom_ids"])?;
    if missing.is_empty() || missing.len() > MAX_ATOMS {
        return Ok(None);
    }
    let rows = queue.claim_debts(WORKER, MAX_JOBS, MAX_SOURCE, now)?;
    if rows.is_empty() || review["debt_count"].as_u64() != Some(rows.len() as u64) {
        return Ok(None);
    }
    let Some(items) = strict_items(&rows, parent, &missing)? else {
        return Ok(None);
    };
    let budget = json!({"max_jobs":MAX_JOBS,"max_source_chars":MAX_SOURCE,
        "max_expected_output_chars":MAX_OUTPUT,"max_atoms":MAX_ATOMS});
    let mut packs = request_budget::pack_items(&items, &budget, "strict-missing")?;
    if packs.len() != 1
        || packs[0]["source_chars"]
            .as_i64()
            .is_none_or(|n| n > MAX_SOURCE)
        || packs[0]["expected_output_chars"]
            .as_i64()
            .is_none_or(|n| n > MAX_OUTPUT)
    {
        return Ok(None);
    }
    Ok(packs.pop())
}

pub(super) fn digest(value: &Value) -> String {
    format!("{:x}", Sha256::digest(value.to_string().as_bytes()))
}

pub(super) fn checkpoint_hash(workspace: &Path) -> Result<String> {
    let path = workspace.join("primary_coverage.db");
    let meta = fs::symlink_metadata(&path)?;
    if !meta.is_file()
        || meta.file_type().is_symlink()
        || path.canonicalize()? != path
        || meta.len() > 64 * 1024 * 1024
    {
        return Err("invalid primary coverage checkpoint".into());
    }
    let bytes = fs::read(path)?;
    if bytes.len() as u64 > 64 * 1024 * 1024 {
        return Err("oversized primary coverage checkpoint".into());
    }
    Ok(format!("{:x}", Sha256::digest(&bytes)))
}

pub(super) fn description(pack: &Value) -> Value {
    json!({"status":"REVIEW_READY","pack":pack,"pack_sha256":digest(pack),
        "estimated_requests":1,"provider_starts":0})
}

fn exact_reply(pack: &Value, reply: &Value) -> Result<Map<String, Value>> {
    if reply["pack_sha256"] != digest(pack) {
        return Err("repair pack changed after review".into());
    }
    let raw = reply["response"]
        .as_str()
        .ok_or("missing recorded repair response")?;
    if raw.len() > 262144 {
        return Err("oversized recorded repair response".into());
    }
    let items = pack["items"].as_array().ok_or("missing repair jobs")?;
    let expected = items
        .iter()
        .map(|item| item["work_id"].as_str().ok_or("invalid debt ID"))
        .collect::<std::result::Result<BTreeSet<_>, _>>()?;
    let mut seen = BTreeSet::new();
    for line in raw.lines().filter(|line| !line.trim().is_empty()) {
        let row: Value = serde_json::from_str(line)?;
        let id = row["debt_id"].as_str().ok_or("missing response debt ID")?;
        if !expected.contains(id) || !seen.insert(id.to_owned()) {
            return Err("unexpected or repeated repair debt ID".into());
        }
    }
    if seen.len() != expected.len() {
        return Err("incomplete reviewed repair response".into());
    }
    let result = debt_response::parse(raw, pack)?;
    let accepted = result["accepted"]
        .as_object()
        .ok_or("invalid repair acceptance")?;
    if accepted.len() != expected.len()
        || result["errors"].as_object().is_none_or(|m| !m.is_empty())
    {
        return Err("repair response failed exact-scope acceptance".into());
    }
    Ok(accepted.clone())
}

fn local_preview(queue: &Queue, input: LocalChapter<'_>) -> Result<Value> {
    let claim = queue
        .claim(input.worker)?
        .ok_or("no local repair finalization")?;
    if claim.task_id != input.parent {
        return Err("foreign local repair task".into());
    }
    let view = queue
        .finalization_view(input.parent, input.worker)?
        .ok_or("lost repair owner")?;
    let payload = view.payload();
    let epub = payload[1].as_str().ok_or("missing retained EPUB")?;
    let chapter = payload[2].as_str().ok_or("missing retained chapter")?;
    let source = epub_import::read_original_chapter(Path::new(epub), chapter)?;
    let document = document_id(chapter, &source);
    let before = payload[3]["recovery_checkpoint"]["coverage"]["segments"]
        .as_array()
        .ok_or("missing retained segments")?;
    let review = build_review(
        LocalChapter {
            document: &document,
            ..input
        },
        &view,
        &source,
    )?;
    let after = review["coverage"]["segments"]
        .as_array()
        .ok_or("missing repaired coverage")?;
    if review["status"] != "READY_FOR_REVIEW"
        || review["coverage"]["missing_atom_ids"]
            .as_array()
            .is_none_or(|ids| !ids.is_empty())
        || before.iter().any(|segment| !after.contains(segment))
    {
        return Err("repair requires additional review or modifies retained coverage".into());
    }
    let html = review["html"].as_str().ok_or("missing local review HTML")?;
    Ok(
        json!({"status":"READY_FOR_REVIEW","preserved_segments":before.len(),
        "total_segments":after.len(),"missing_atom_count":0,"provider_starts":0,
        "document_id":document,
        "html_sha256":format!("{:x}", Sha256::digest(html.as_bytes()))}),
    )
}

/// Validate a recorded response in a private restored queue. No durable import.
pub(super) fn preview(
    queue: &Queue,
    input: LocalChapter<'_>,
    pack: &Value,
    reply: &Value,
    now: f64,
) -> Result<Value> {
    let accepted = exact_reply(pack, reply)?;
    let report = queue.complete_debts(WORKER, &accepted, &Map::new(), now)?;
    if report["accepted"].as_u64() != Some(accepted.len() as u64)
        || queue.debt_results(input.parent)?["completed"]
            .as_array()
            .map(Vec::len)
            != Some(accepted.len())
    {
        return Err("repair completion did not match reviewed jobs".into());
    }
    local_preview(queue, input)
}
