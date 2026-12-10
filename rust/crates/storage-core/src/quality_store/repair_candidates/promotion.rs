//! Register the verified revision and replay its exact durable lineage.
use super::super::{
    base::{required, time, QualityStore},
    revisions::{read_revision, read_snapshot},
};
use super::{
    row,
    scope::replacements,
    verification::{check_final, checked_candidate, read_context},
};
use crate::Result;
use fuul_source_core::epub_batch::BatchGlossary;
use rusqlite::{Connection, TransactionBehavior};
use serde_json::{json, Value};

mod lineage;

fn promote_pending(
    conn: &Connection,
    id: i64,
    candidate: &Value,
    context: &BatchGlossary<'_>,
    now: f64,
) -> Result<i64> {
    let verified = read_context(conn, id)?.ok_or("missing verified context")?;
    let proof = verified
        .verified()
        .ok_or("repair has no resolved verifier proof")?;
    let edges = candidate["candidate_provenance"]
        .as_array()
        .ok_or("missing candidate provenance")?;
    let changes = replacements(&verified.draft, edges)?;
    let (html, _) = checked_candidate(&verified.draft, &changes, context)?;
    check_final(verified.draft.snapshot.row(), &html, context)?;
    let result = lineage::commit(conn, &verified.draft, candidate, &proof, now)?;
    row::update(conn, id, "accepted", &candidate["verification_result"], now)?;
    row::quality(conn, verified.draft.revision_id(), "rejected")?;
    Ok(result)
}

fn replay(conn: &Connection, candidate: &Value, context: &BatchGlossary<'_>) -> Result<i64> {
    let revision = candidate["draft_revision_id"]
        .as_i64()
        .ok_or("missing draft revision")?;
    let draft = read_snapshot(conn, revision)?.ok_or("missing draft")?;
    let html = required(candidate, "candidate_content")?;
    check_final(draft.row(), html, context)?;
    lineage::accepted(conn, candidate, &draft)
}

impl QualityStore {
    /// The project owner checks the mapped file and original EPUB before
    /// committing. A failed file write can replay the accepted lineage.
    pub(crate) fn promote_repair(
        &mut self,
        expected: &Value,
        context: &BatchGlossary<'_>,
        now: f64,
    ) -> Result<Value> {
        time(now)?;
        let id = expected["candidate_id"]
            .as_i64()
            .ok_or("missing candidate ID")?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let candidate = row::get(&tx, id)?.ok_or("missing candidate")?;
        if &candidate != expected {
            return Err("repair candidate changed before commit".into());
        }
        let result = match candidate["verification_status"].as_str() {
            Some("accepted") => replay(&tx, &candidate, context)?,
            Some("pending") => promote_pending(&tx, id, &candidate, context, now)?,
            _ => return Err("repair candidate is not eligible for promotion".into()),
        };
        let row = read_revision(&tx, result)?.ok_or("missing final revision")?;
        tx.commit()?;
        Ok(
            json!({"status":"REPAIR_REGISTERED","candidate_id":id,"revision_id":result,
            "quality_status":row["quality_status"]}),
        )
    }
}
