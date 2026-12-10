//! Stage a paid local repair before verification; rebuild scope after restart.
//! No promotion to accepted revision or external publication in this module.
use super::{
    base::{required, time, QualityStore},
    findings::audit_status,
};
use crate::Result;
use fuul_source_core::{epub_batch::BatchGlossary, publication_gate, quality::repair};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};

mod promotion;
mod row;
mod scope;
pub use scope::RepairDraft;
use scope::{materialize, read_draft, replacements};

#[derive(Clone, Debug, PartialEq)]
pub struct RepairVerification {
    candidate: Value,
    draft: RepairDraft,
    payload: Value,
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

fn quality(conn: &Connection, revision: i64, status: &str) -> Result<()> {
    if conn.execute(
        "UPDATE translation_revisions SET quality_status=? WHERE revision_id=?",
        params![status, revision],
    )? != 1
    {
        return Err("missing repair draft revision".into());
    }
    Ok(())
}

fn read_context(conn: &Connection, candidate_id: i64) -> Result<Option<RepairVerification>> {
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

fn checked_candidate(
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

fn verification_result(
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

impl QualityStore {
    pub fn repair_candidate(&self, id: i64) -> Result<Option<Value>> {
        row::get(&self.conn, id)
    }

    pub fn pending_repair_candidates(&self, revision: i64) -> Result<Vec<Value>> {
        row::pending(&self.conn, revision)
    }

    /// Do not start another generation while a durable candidate is pending.
    pub fn prepare_repair(&self, revision: i64) -> Result<Option<RepairDraft>> {
        let tx = self.conn.unchecked_transaction()?;
        let draft = if row::pending(&tx, revision)?.is_empty() {
            read_draft(&tx, revision, None)?
        } else {
            None
        };
        tx.commit()?;
        Ok(draft)
    }

    /// Recompute exact candidate and deterministic gate under current draft
    /// ownership. All writes are local, atomic and before the verify request.
    pub fn save_repair_candidate(
        &mut self,
        expected: &RepairDraft,
        changes: &Value,
        context: &BatchGlossary<'_>,
        now: f64,
    ) -> Result<Value> {
        time(now)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if let Some(candidate) = row::pending(&tx, expected.revision_id())?.first() {
            return Ok(
                json!({"status":"ALREADY_PENDING","candidate_id":candidate["candidate_id"]}),
            );
        }
        if read_draft(&tx, expected.revision_id(), None)?.as_ref() != Some(expected) {
            return Ok(json!({"status":"STALE_DRAFT"}));
        }
        let (html, edges) = match checked_candidate(expected, changes, context) {
            Ok(candidate) => candidate,
            Err(error) => {
                return Ok(json!({"status":"CANDIDATE_REJECTED","reason":error.to_string()}))
            }
        };
        let id = row::insert(&tx, expected, &html, &edges, now)?;
        quality(&tx, expected.revision_id(), "repair_pending_verify")?;
        tx.commit()?;
        Ok(json!({"status":"REPAIR_PENDING_VERIFY","candidate_id":id}))
    }

    pub fn prepare_repair_verification(
        &self,
        candidate_id: i64,
    ) -> Result<Option<RepairVerification>> {
        let tx = self.conn.unchecked_transaction()?;
        let context = read_context(&tx, candidate_id)?;
        tx.commit()?;
        Ok(context)
    }

    /// Record the independently validated result. A resolved candidate stays
    /// pending with a durable proof until the separate revision/file promotion.
    pub fn save_repair_verdict(
        &mut self,
        expected: &RepairVerification,
        raw: Option<&str>,
        error: Option<&str>,
        now: f64,
    ) -> Result<Value> {
        time(now)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if read_context(&tx, expected.candidate_id())?.as_ref() != Some(expected) {
            return Ok(json!({"status":"STALE_CANDIDATE"}));
        }
        if let Some(proof) = expected.verified() {
            return Ok(json!({"status":"VERIFIED_AWAITING_PROMOTION","verification":proof}));
        }
        let result = verification_result(expected, raw, error);
        let status = match result["status"].as_str() {
            Some("resolved") => "VERIFIED_AWAITING_PROMOTION",
            Some("rejected") => "REPAIR_REJECTED",
            _ => "REPAIR_PENDING_VERIFY",
        };
        let revision = expected.draft.revision_id();
        let terminal = status == "REPAIR_REJECTED";
        row::update(
            &tx,
            expected.candidate_id(),
            if terminal { "rejected" } else { "pending" },
            &result,
            now,
        )?;
        if terminal {
            quality(&tx, revision, audit_status(&tx, revision, true)?)?;
        }
        tx.commit()?;
        Ok(json!({"status":status,"candidate_id":expected.candidate_id(),"verification":result}))
    }
}


impl QualityStore {
    /// Register the verified revision and repair lineage atomically. The
    /// project owner must check the mapped file and original EPUB first.
    /// On a failed file replacement, the same accepted candidate can be
    /// replayed through its existing lineage without new API calls.
    pub(crate) fn promote_repair(
        &mut self,
        expected: &Value,
        context: &BatchGlossary<'_>,
        now: f64,
    ) -> Result<Value> {
        time(now)?;
        let id = expected["candidate_id"].as_i64().ok_or("missing candidate ID")?;
        let tx = self.conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let candidate = row::get(&tx,id)?.ok_or("missing candidate")?;
        if &candidate != expected {
            return Err("repair candidate changed before commit".into());
        }
        let revision = candidate["draft_revision_id"].as_i64().ok_or("missing draft revision")?;
        let result = match candidate["verification_status"].as_str() {
            Some("accepted") => {
                let draft = super::revisions::read_snapshot(&tx,revision)?.ok_or("missing draft")?;
                let html = required(&candidate,"candidate_content")?;
                check_final(draft.row(),html,context)?;
                promotion::accepted(&tx,&candidate,&draft)?
            }
            Some("pending") => {
                let verified = read_context(&tx,id)?.ok_or("missing verified context")?;
                let proof = verified.verified().ok_or("repair has no resolved verifier proof")?;
                let edges = candidate["candidate_provenance"].as_array().ok_or("missing candidate provenance")?;
                let changes = replacements(&verified.draft,edges)?;
                let (html,_) = checked_candidate(&verified.draft,&changes,context)?;
                check_final(verified.draft.snapshot.row(),&html,context)?;
                let result = promotion::commit(&tx,&verified.draft,&candidate,&proof,now)?;
                // Preserve the full proof (including exact verifier scope) for
                // recovery after the local DB transaction and before file I/O.
                row::update(&tx,id,"accepted",&candidate["verification_result"],now)?;
                quality(&tx,revision,"rejected")?;
                result
            }
            _ => return Err("repair candidate is not eligible for promotion".into()),
        };
        let row = super::revisions::read_revision(&tx,result)?.ok_or("missing final revision")?;
        tx.commit()?;
        Ok(json!({"status":"REPAIR_REGISTERED","candidate_id":id,"revision_id":result,
            "quality_status":row["quality_status"]}))
    }
}

fn check_final(draft: &Value, html: &str, context: &BatchGlossary<'_>) -> Result<()> {
    let source = required(draft,"source_content")?;
    let path = required(draft,"original_path")?;
    if context.check_chapter(path,source,html)?["status"] != "CHECKED" {
        return Err("current chapter context rejected verified repair".into());
    }
    // Finalization is allowed to validate but not silently change the text or
    // invalidate the verified target paths. Review such cases separately.
    if publication_gate::finalize(source,html,path)? != html {
        return Err("final cleanup changes verified candidate; review required".into());
    }
    Ok(())
}
