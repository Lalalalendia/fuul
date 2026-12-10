//! Original repair_candidates row encoding; no new schema or private journal.
use super::super::base::{canonical, query, required, sha};
use crate::Result;
use rusqlite::{params, Connection};
use serde_json::{json, Value};

fn decode(mut row: Value) -> Result<Value> {
    let raw = row.as_object_mut().ok_or("invalid repair candidate row")?;
    for (stored, key) in [
        ("candidate_provenance_json", "candidate_provenance"),
        ("source_unit_ids_json", "source_unit_ids"),
        ("target_slot_ids_json", "target_slot_ids"),
        ("finding_keys_json", "finding_keys"),
        ("verification_json", "verification_result"),
    ] {
        let value = match raw.remove(stored) {
            Some(Value::String(text)) if !text.is_empty() => serde_json::from_str(&text)?,
            _ if key == "verification_result" => Value::Null,
            _ => return Err("missing candidate metadata".into()),
        };
        raw.insert(key.to_owned(), value);
    }
    if row["candidate_hash"] != sha(required(&row, "candidate_content")?) {
        return Err("repair candidate content hash mismatch".into());
    }
    Ok(row)
}

pub(super) fn get(conn: &Connection, id: i64) -> Result<Option<Value>> {
    query(
        conn,
        "SELECT * FROM repair_candidates WHERE candidate_id=?",
        [id],
    )?
    .into_iter()
    .next()
    .map(decode)
    .transpose()
}

pub(super) fn pending(conn: &Connection, revision: i64) -> Result<Vec<Value>> {
    query(conn,"SELECT * FROM repair_candidates WHERE draft_revision_id=? AND verification_status='pending' ORDER BY candidate_id",[revision])?
        .into_iter().map(decode).collect()
}

pub(super) fn insert(
    conn: &Connection,
    draft: &super::scope::RepairDraft,
    html: &str,
    edges: &[Value],
    now: f64,
) -> Result<i64> {
    let hash = sha(html);
    conn.execute(
        "INSERT INTO repair_candidates
         (draft_revision_id,candidate_hash,candidate_content,candidate_provenance_json,
          source_unit_ids_json,target_slot_ids_json,finding_keys_json,verification_status,
          verification_json,error,created_at,updated_at)
         VALUES (?,?,?,?,?,?,?,'pending',NULL,NULL,?,?)",
        params![
            draft.revision_id(),
            hash,
            html,
            canonical(&json!(edges)),
            canonical(&json!(draft.sources)),
            canonical(&json!(draft.slots)),
            canonical(&json!(draft.keys)),
            now,
            now
        ],
    )?;
    Ok(conn.last_insert_rowid())
}

pub(super) fn update(
    conn: &Connection,
    id: i64,
    status: &str,
    result: &Value,
    now: f64,
) -> Result<()> {
    let changed = conn.execute(
        "UPDATE repair_candidates SET verification_status=?,verification_json=?,error=?,updated_at=?
         WHERE candidate_id=? AND verification_status='pending'",
        params![status,canonical(result),result["error"].as_str(),now,id])?;
    if changed != 1 {
        return Err("repair candidate state changed".into());
    }
    Ok(())
}

pub(super) fn quality(conn: &Connection, revision: i64, status: &str) -> Result<()> {
    if conn.execute(
        "UPDATE translation_revisions SET quality_status=? WHERE revision_id=?",
        params![status, revision],
    )? != 1
    {
        return Err("missing repair draft revision".into());
    }
    Ok(())
}
