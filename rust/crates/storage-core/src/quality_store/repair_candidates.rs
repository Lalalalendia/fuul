//! Stage a paid local repair before verification; rebuild scope after restart.
use super::{
    base::{time, QualityStore},
    findings::audit_status,
};
use crate::Result;
use fuul_source_core::epub_batch::BatchGlossary;
use rusqlite::TransactionBehavior;
use serde_json::{json, Value};

mod promotion;
mod row;
mod scope;
mod verification;
use scope::read_draft;
pub use scope::RepairDraft;
pub use verification::RepairVerification;
use verification::{checked_candidate, read_context, verification_result};

impl QualityStore {
    pub fn repair_candidate(&self, id: i64) -> Result<Option<Value>> {
        row::get(&self.conn, id)
    }

    /// Original project-wide pending candidate list, independent of the
    /// translation session's initial chapter selection.
    pub fn pending_repair_ids(&self) -> Result<Vec<i64>> {
        let mut stmt = self.conn.prepare(
            "SELECT candidate_id FROM repair_candidates WHERE verification_status='pending' ORDER BY candidate_id",
        )?;
        let ids = stmt.query_map([], |row| row.get::<_, i64>(0))?;
        Ok(ids.collect::<rusqlite::Result<Vec<_>>>()?)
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
        row::quality(&tx, expected.revision_id(), "repair_pending_verify")?;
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
            row::quality(&tx, revision, audit_status(&tx, revision, true)?)?;
        }
        tx.commit()?;
        Ok(json!({"status":status,"candidate_id":expected.candidate_id(),"verification":result}))
    }
}
