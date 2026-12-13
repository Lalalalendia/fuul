//! Changes address loaded JSON/SQLite storage positions, not sorted GUI rows.
use crate::Result;
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    time::{SystemTime, UNIX_EPOCH},
};

const MAX_CHANGES: usize = 4096;
const MAX_FIELD_BYTES: usize = 32768;

fn entry(existing: Option<&Value>, value: &Value) -> Result<Value> {
    let original = value["original"]
        .as_str()
        .ok_or("missing original")?
        .trim();
    let rus = value["rus"].as_str().ok_or("missing translation")?;
    let note = value["note"].as_str().ok_or("missing note")?;
    if original.is_empty()
        || [original, rus, note]
            .iter()
            .any(|s| s.len() > MAX_FIELD_BYTES)
    {
        return Err("invalid manual glossary term".into());
    }
    let mut row = existing
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    row.remove("translation");
    row.remove("updated_at");
    row.insert("original".into(), json!(original));
    row.insert("rus".into(), json!(rus));
    row.insert("note".into(), json!(note));
    if !row.get("timestamp").is_some_and(Value::is_number) {
        row.insert(
            "timestamp".into(),
            json!(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64()),
        );
    }
    Ok(Value::Object(row))
}

fn changes_by_index(
    base: &[Value],
    changes: &[Value],
) -> Result<(BTreeMap<usize, Option<Value>>, Vec<Value>)> {
    if changes.is_empty() || changes.len() > MAX_CHANGES {
        return Err("invalid manual glossary patch size".into());
    }
    let mut replacements = BTreeMap::new();
    let mut added = Vec::new();
    for change in changes {
        let row = change.get("row").ok_or("missing glossary patch row")?;
        if let Some(index) = change.get("index") {
            let index = usize::try_from(index.as_u64().ok_or("invalid glossary index")?)?;
            let old = base.get(index).ok_or("glossary index outside snapshot")?;
            let replacement = if row.is_null() {
                None
            } else {
                Some(entry(Some(old), row)?)
            };
            if replacements.insert(index, replacement).is_some() {
                return Err("duplicate glossary patch index".into());
            }
        } else {
            added.push(entry(None, row)?);
        }
    }
    Ok((replacements, added))
}

pub(super) fn apply(base: &[Value], changes: &[Value]) -> Result<Vec<Value>> {
    let (mut replacements, added) = changes_by_index(base, changes)?;
    let mut target = Vec::with_capacity(base.len() + added.len());
    for (index, row) in base.iter().enumerate() {
        match replacements.remove(&index) {
            Some(Some(value)) => target.push(value),
            Some(None) => {}
            None => {
                // SQL fallback rows gain the same timestamp as a normal UI save.
                // Keep all additional existing JSON fields and historical rows.
                let value = json!({
                    "original":row["original"],"rus":row.get("rus").or_else(||row.get("translation")).and_then(Value::as_str).unwrap_or(""),
                    "note":row["note"].as_str().unwrap_or("")
                });
                target.push(entry(Some(row), &value)?);
            }
        }
    }
    target.extend(added);
    Ok(target)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn patch_preserves_order_history_and_timestamp() {
        let base = vec![
            json!({"original":"甲","rus":"A","note":"","timestamp":1.0,"extra":"keep"}),
            json!({"original":"甲","rus":"B","note":"","timestamp":2.0}),
            json!({"original":"乙","rus":"C","note":""}),
        ];
        let edits = vec![
            json!({"index":2,"row":null}),
            json!({"index":0,"row":{"original":"甲","rus":"Первый","note":"n"}}),
            json!({"row":{"original":"丙","rus":"Третий","note":""}}),
        ];
        let target = apply(&base, &edits).unwrap();
        assert_eq!(target.len(), 3);
        assert_eq!(target[0]["extra"], "keep");
        assert_eq!(target[0]["timestamp"], 1.0);
        assert_eq!(target[1], base[1]);
        assert_eq!(target[2]["original"], "丙");
        assert!(apply(&base, &[edits[1].clone(), edits[1].clone()]).is_err());
    }
}
