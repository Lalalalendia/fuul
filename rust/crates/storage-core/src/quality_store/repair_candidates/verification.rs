//! Candidate identity, deterministic gates and exact scoped proof.
use super::super::base::required;
use super::{
    row,
    scope::{materialize, read_draft, replacements, RepairDraft},
};
use crate::Result;
use fuul_source_core::{epub_batch::BatchGlossary, publication_gate, quality::repair};
use rusqlite::Connection;
use serde_json::{json, Value};

#[derive(Clone, Debug, PartialEq)]
pub struct RepairVerification {
    pub(super) candidate: Value,
    pub(super) draft: RepairDraft,
    pub(super) payload: Value,
}

impl RepairVerification {
    pub fn candidate_id(&self) -> i64 {
        self.candidate["candidate_id"]
            .as_i64()
            .expect("checked candidate identity")
    }

    pub fn payload(&self) -> &Value {
        &self.payload
    }

    /// A valid resolved verdict is already durable. Do not spend another
    /// request just because promotion has not yet been implemented/executed.
    pub fn verified(&self) -> Option<Value> {
        let stored = &self.candidate["verification_result"];
        if stored["completed"] != true || stored["status"] != "resolved" {
            return None;
        }
        let raw = json!({"verdicts":stored["verdicts"]}).to_string();
        let parsed = repair::parse_verification(&raw, &self.payload).ok()?;
        (parsed["status"] == "resolved").then_some(parsed)
    }
}

pub(super) fn read_context(
    conn: &Connection,
    candidate_id: i64,
) -> Result<Option<RepairVerification>> {
    let Some(candidate) = row::get(conn, candidate_id)? else {
        return Ok(None);
    };
    if candidate["verification_status"] != "pending" {
        return Ok(None);
    }
    let revision = candidate["draft_revision_id"]
        .as_i64()
        .ok_or("missing draft revision")?;
    let keys: Vec<String> = serde_json::from_value(candidate["finding_keys"].clone())?;
    let draft = read_draft(conn, revision, Some(&keys))?.ok_or("repair draft unavailable")?;
    if candidate["target_slot_ids"] != json!(draft.slots)
        || candidate["source_unit_ids"] != json!(draft.sources)
    {
        return Err("durable candidate scope changed".into());
    }
    let edges = candidate["candidate_provenance"]
        .as_array()
        .ok_or("missing candidate provenance")?;
    let changes = replacements(&draft, edges)?;
    let (html, expected_edges) = materialize(&draft, &changes)?;
    if candidate["candidate_content"] != html || *edges != expected_edges {
        return Err("durable candidate no longer matches draft and provenance".into());
    }
    let payload = repair::build_verification(&draft.plan, &changes)?;
    Ok(Some(RepairVerification {
        candidate,
        draft,
        payload,
    }))
}

pub(super) fn checked_candidate(
    draft: &RepairDraft,
    changes: &Value,
    context: &BatchGlossary<'_>,
) -> Result<(String, Vec<Value>)> {
    let (html, edges) = materialize(draft, changes)?;
    let original = draft.snapshot.row();
    let source = required(original, "source_content")?;
    let path = required(original, "original_path")?;
    let report = context.check_chapter(path, source, &html)?;
    if report["status"] != "CHECKED" {
        return Err(format!("deterministic repair QA rejected: {report}").into());
    }
    let (valid, reason) = publication_gate::validate(source, &html, path);
    if !valid {
        return Err(reason.into());
    }
    Ok((html, edges))
}

pub(super) fn verification_result(
    context: &RepairVerification,
    raw: Option<&str>,
    error: Option<&str>,
) -> Value {
    let mut result = match raw.map(|raw| repair::parse_verification(raw, &context.payload)) {
        Some(Ok(parsed)) => parsed,
        _ => json!({"completed":false,"status":"pending","verdicts":[],
            "error_type":"VerificationUnavailable","error":error.unwrap_or("invalid or incomplete scoped verify response")}),
    };
    result["verification_payload"] = context.payload.clone();
    result
}

pub(super) fn check_final(draft: &Value, html: &str, context: &BatchGlossary<'_>) -> Result<()> {
    let source = required(draft, "source_content")?;
    let path = required(draft, "original_path")?;
    if context.check_chapter(path, source, html)?["status"] != "CHECKED" {
        return Err("current chapter context rejected verified repair".into());
    }
    // Finalization is allowed to validate but not silently change the text or
    // invalidate the verified target paths. Review such cases separately.
    if publication_gate::finalize(source, html, path)? != html {
        return Err("final cleanup changes verified candidate; review required".into());
    }
    Ok(())
}
