//! Atomic revision lineage and finding settlement. File replacement belongs
//! to the project-map owner, never to the quality database.
use super::super::super::{
    base::{canonical, query, required, sha},
    edges,
    findings::persist_audit,
    revisions::{read_snapshot, AuditSnapshot},
};
use super::super::scope::{decode, RepairDraft};
use crate::Result;
use rusqlite::{params, Connection};
use serde_json::{json, Value};

pub(super) fn latest(conn: &Connection, draft: &Value) -> Result<i64> {
    Ok(conn.query_row(
        "SELECT r.revision_id FROM translation_revisions r
         JOIN source_documents d ON d.document_id=r.document_id
         WHERE d.original_path=? AND r.version_suffix=?
         ORDER BY r.revision_id DESC LIMIT 1",
        params![
            required(draft, "original_path")?,
            required(draft, "version_suffix")?
        ],
        |row| row.get(0),
    )?)
}

fn result_revision(
    conn: &Connection,
    draft: &Value,
    html: &str,
    provenance: &[Value],
    now: f64,
) -> Result<i64> {
    let document = required(draft, "document_id")?;
    conn.execute(
        "INSERT INTO translation_revisions
         (document_id,version_suffix,translation_hash,translated_content,provider_id,quality_status,created_at)
         VALUES (?,?,?,?,?,'pending',?)",
        params![document,required(draft,"version_suffix")?,sha(html),html,draft["provider_id"].as_str(),now],
    )?;
    let result = conn.last_insert_rowid();
    edges::replace(conn, result, document, provenance, now)?;
    Ok(result)
}

fn settle_findings(
    conn: &Connection,
    draft: &RepairDraft,
    result: i64,
    proof: &Value,
    now: f64,
) -> Result<()> {
    let findings = draft.rows.iter().map(decode).collect::<Result<Vec<_>>>()?;
    let mut remaining = Vec::new();
    for finding in findings {
        let key = required(&finding, "finding_key")?;
        let resolved = draft.keys.iter().any(|k| k == key)
            || finding["code"] == "TARGETED_REPAIR_PENDING_VERIFY";
        if resolved {
            let id = finding["finding_id"].as_i64().ok_or("missing finding ID")?;
            if conn.execute(
                "UPDATE quality_findings SET resolved_at=? WHERE finding_id=? AND revision_id=? AND resolved_at IS NULL",
                params![now,id,draft.revision_id()],
            )? != 1 {
                return Err("repair finding changed".into());
            }
        } else {
            remaining.push(finding);
        }
    }
    persist_audit(
        conn,
        result,
        &json!({"completed":true,"findings":remaining,"repair_verification":proof}),
        now,
    )?;
    Ok(())
}

pub(super) fn commit(
    conn: &Connection,
    draft: &RepairDraft,
    candidate: &Value,
    proof: &Value,
    now: f64,
) -> Result<i64> {
    let original = draft.snapshot.row();
    if latest(conn, original)? != draft.revision_id() {
        return Err("newer translation revision exists".into());
    }
    let html = required(candidate, "candidate_content")?;
    let provenance = candidate["candidate_provenance"]
        .as_array()
        .ok_or("missing candidate provenance")?;
    let result = result_revision(conn, original, html, provenance, now)?;
    settle_findings(conn, draft, result, proof, now)?;
    conn.execute(
        "INSERT INTO revision_repairs
         (source_revision_id,result_revision_id,source_unit_ids_json,target_slot_ids_json,
          verification_status,verification_json,created_at)
         VALUES (?,?,?,?,'verified',?,?)",
        params![
            draft.revision_id(),
            result,
            canonical(&json!(draft.sources)),
            canonical(&json!(draft.slots)),
            canonical(proof),
            now
        ],
    )?;
    Ok(result)
}

fn comparable(edges: &[Value]) -> Vec<Value> {
    edges
        .iter()
        .cloned()
        .map(|mut edge| {
            if let Some(fields) = edge.as_object_mut() {
                fields.remove("revision_id");
            }
            edge
        })
        .collect()
}

/// Recovery after the quality transaction but before the file write. Require
/// the exact repair lineage, current final revision and complete graph.
pub(super) fn accepted(conn: &Connection, candidate: &Value, draft: &AuditSnapshot) -> Result<i64> {
    let rows = query(conn,
        "SELECT l.* FROM revision_repairs l JOIN translation_revisions r ON r.revision_id=l.result_revision_id
         WHERE l.source_revision_id=? AND r.translation_hash=? AND l.verification_status='verified'",
        params![draft.revision_id(),required(candidate,"candidate_hash")?],
    )?;
    let [link] = rows.as_slice() else {
        return Err("accepted candidate missing unique repair lineage".into());
    };
    let result = link["result_revision_id"]
        .as_i64()
        .ok_or("missing repair result ID")?;
    let snapshot = read_snapshot(conn, result)?.ok_or("missing repair result revision")?;
    let candidate_edges = candidate["candidate_provenance"]
        .as_array()
        .ok_or("missing candidate provenance")?;
    verify_link(link, candidate)?;
    if latest(conn, draft.row())? != result
        || snapshot.row()["document_id"] != draft.row()["document_id"]
        || snapshot.row()["version_suffix"] != draft.row()["version_suffix"]
        || snapshot.row()["translated_content"] != candidate["candidate_content"]
        || comparable(snapshot.provenance()) != comparable(candidate_edges)
    {
        return Err("accepted repair lineage is stale or inconsistent".into());
    }
    Ok(result)
}

fn verify_link(link: &Value, candidate: &Value) -> Result<()> {
    let proof: Value = serde_json::from_str(required(link, "verification_json")?)?;
    let stored = &candidate["verification_result"];
    let payload = &stored["verification_payload"];
    let parsed = fuul_source_core::quality::repair::parse_verification(
        &json!({"verdicts":stored["verdicts"]}).to_string(),
        payload,
    )?;
    if proof != parsed
        || parsed["status"] != "resolved"
        || serde_json::from_str::<Value>(required(link, "source_unit_ids_json")?)?
            != candidate["source_unit_ids"]
        || serde_json::from_str::<Value>(required(link, "target_slot_ids_json")?)?
            != candidate["target_slot_ids"]
    {
        return Err("accepted repair proof is inconsistent".into());
    }
    Ok(())
}
