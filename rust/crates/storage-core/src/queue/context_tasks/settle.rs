//! Retain a paid reply under the exact claim; commit derived files locally.
use super::{
    super::{
        finalization::{view, Finalization},
        state::Queue,
    },
    capture::ContextBatch,
};
use crate::Result;
use fuul_source_core::chapter_context_wire as wire;
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

const KEY: &str = "_fuul_context_reply_v1";

fn current_owner(conn: &Connection, owned: &Finalization) -> Result<bool> {
    Ok(view(conn, owned.parent(), &owned.worker)?.as_ref() == Some(owned))
}

fn metadata(payload: &mut Value) -> Result<&mut serde_json::Map<String, Value>> {
    let values = payload.as_array_mut().ok_or("invalid context payload")?;
    if values.len() == 3 {
        values.push(json!({}));
    }
    if values.get(3).is_some_and(Value::is_null) {
        values[3] = json!({});
    }
    values
        .get_mut(3)
        .and_then(Value::as_object_mut)
        .ok_or_else(|| "invalid context metadata".into())
}

fn selected(batch: &ContextBatch<'_>, ids: &Value) -> Result<Vec<Value>> {
    let ids = ids.as_array().ok_or("missing requested context ids")?;
    let mut seen = HashSet::new();
    let mut docs = Vec::new();
    for id in ids {
        let id = id.as_str().ok_or("invalid context id")?;
        if !seen.insert(id) {
            return Err("duplicate requested context id".into());
        }
        let doc = batch
            .documents()
            .iter()
            .find(|doc| doc["id"] == id)
            .ok_or("unknown context id")?;
        docs.push(doc.clone());
    }
    if docs.is_empty() {
        return Err("empty requested context ids".into());
    }
    Ok(docs)
}

fn write_payload(
    conn: &Connection,
    owned: &Finalization,
    payload: &Value,
    status: &str,
) -> Result<()> {
    if conn.execute("UPDATE tasks SET payload=?,status=? WHERE task_id=? AND worker_id=? AND status='in_progress'",
        params![payload.to_string(),status,owned.parent(),owned.worker])? != 1
    {
        return Err("context ownership lost".into());
    }
    Ok(())
}

impl Finalization {
    pub fn context_checkpoint(&self) -> Option<&Value> {
        self.payload()[3].get(KEY)
    }
}

impl Queue {
    pub fn stage_context_reply(
        &self,
        owned: &Finalization,
        batch: &ContextBatch<'_>,
        pending: &[Value],
        raw: &str,
        partial: bool,
    ) -> Result<Option<Finalization>> {
        let ids = json!(pending.iter().map(|doc| &doc["id"]).collect::<Vec<_>>());
        let docs = selected(batch, &ids)?;
        if docs != pending {
            return Err("context request documents changed".into());
        }
        let (payload, _) = wire::decode_response(raw, partial, false)?;
        wire::validate_response(&payload, &docs)?;
        self.write(|tx| {
            if !current_owner(tx, owned)? {
                return Ok(None);
            }
            batch.recheck(owned)?;
            if owned.context_checkpoint().is_some() {
                return Err("context response already retained".into());
            }
            let mut payload = owned.payload().clone();
            metadata(&mut payload)?.insert(
                KEY.into(),
                json!({
                    "scope":batch.scope(),"ids":ids,"raw":raw,"partial":partial
                }),
            );
            write_payload(tx, owned, &payload, "in_progress")?;
            view(tx, owned.parent(), &owned.worker)
        })
    }

    pub fn settle_context_batch(
        &self,
        owned: &Finalization,
        batch: &ContextBatch<'_>,
        now: f64,
    ) -> Result<Option<Value>> {
        if !now.is_finite() {
            return Err("invalid context timestamp".into());
        }
        self.write(|tx| {
            if !current_owner(tx, owned)? {
                return Ok(None);
            }
            batch.recheck(owned)?;
            let (rows, partial) = checkpoint_rows(owned, batch)?;
            let result = settle(batch, &rows, partial, now)?;
            let mut payload = owned.payload().clone();
            metadata(&mut payload)?.remove(KEY);
            let status = if result["status"] == "CONTEXT_SETTLED" {
                "completed"
            } else {
                "in_progress"
            };
            write_payload(tx, owned, &payload, status)?;
            Ok(Some(result))
        })
    }
}

fn checkpoint_rows(owned: &Finalization, batch: &ContextBatch<'_>) -> Result<(Vec<Value>, bool)> {
    let Some(reply) = owned.context_checkpoint() else {
        if !batch.pending()?.is_empty() {
            return Err("context cache incomplete without retained response".into());
        }
        return Ok((Vec::new(), false));
    };
    if reply["scope"] != batch.scope() {
        return Err("retained context scope changed".into());
    }
    let docs = selected(batch, &reply["ids"])?;
    let raw = reply["raw"]
        .as_str()
        .ok_or("invalid retained context raw")?;
    let partial = reply["partial"]
        .as_bool()
        .ok_or("invalid retained context partial flag")?;
    let (payload, partial) = wire::decode_response(raw, partial, false)?;
    let (rows, _) = wire::validate_response(&payload, &docs)?;
    Ok((rows, partial))
}

fn settle(batch: &ContextBatch<'_>, rows: &[Value], partial: bool, now: f64) -> Result<Value> {
    let by_id: HashMap<_, _> = rows
        .iter()
        .filter_map(|row| row["id"].as_str().map(|id| (id, row)))
        .collect();
    let (mut cached, mut saved, mut conflicts) = (0usize, 0usize, 0usize);
    let mut missing = Vec::new();
    for doc in batch.documents() {
        let id = doc["id"].as_str().ok_or("missing context id")?;
        let snapshot = if let Some(snapshot) = batch.current(doc)? {
            cached += 1;
            snapshot
        } else if let Some(row) = by_id.get(id) {
            saved += 1;
            batch.save_row(doc, row, now)?
        } else {
            missing.push(id);
            continue;
        };
        conflicts += batch.refresh_conflicts(&snapshot, now)?;
    }
    Ok(
        json!({"status":if missing.is_empty() {"CONTEXT_SETTLED"} else {"CONTEXT_INCOMPLETE"},
        "cached":cached,"saved":saved,"missing":missing,"conflicts":conflicts,"partial":partial}),
    )
}
