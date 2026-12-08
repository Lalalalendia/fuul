//! Pure retention and automatic skip decisions. No filesystem mutations.
use crate::Result;
use serde_json::{json, Value};
use std::collections::BTreeSet;

const MAX_BACKUPS: usize = 7;

fn validated_name(name: &str) -> bool {
    name.starts_with("db_")
        && name.ends_with(".zip")
        && !name.contains('/')
        && !name.contains('\\')
        && !name.contains(':')
        && !name.contains('\0')
}

/// Input is the ordered enumeration of independently validated backup records.
/// Preserve stable ties just as Python list.sort(reverse=True) does. No paths
/// from manifest data are ever interpreted as a filesystem operation here.
fn sorted_records(records: &[Value]) -> Result<Vec<&Value>> {
    let mut names = BTreeSet::new();
    for record in records {
        let name = record["name"].as_str().ok_or("missing archive name")?;
        if !validated_name(name) || !names.insert(name.to_lowercase()) {
            return Err("invalid or colliding archive name".into());
        }
        record["created_at"]
            .as_str()
            .ok_or("missing creation time")?;
        record["reason"].as_str().ok_or("missing reason")?;
    }
    let mut sorted = records.iter().collect::<Vec<_>>();
    sorted.sort_by(|a, b| b["created_at"].as_str().cmp(&a["created_at"].as_str()));
    Ok(sorted)
}

fn automatic_signature(value: &Value) -> Result<Value> {
    let items = value["databases"]
        .as_array()
        .ok_or("invalid database signature")?;
    let mut kept = Vec::new();
    for item in items {
        let path = item["path"].as_str().ok_or("invalid signature path")?;
        if path != "diagnostics.sqlite3" {
            kept.push(item.clone());
        }
    }
    Ok(json!({"databases":kept}))
}

/// Latest automatic manifest with an object signature is authoritative.
/// Manual/safety backups do not reset the automatic baseline. Preserve
/// exact reason matching and ignore only the diagnostics database.
pub fn should_skip(records: &[Value], current: &Value, requested: bool) -> Result<bool> {
    if !requested {
        return Ok(false);
    }
    let current = automatic_signature(current)?;
    for record in sorted_records(records)? {
        if matches!(record["reason"].as_str(), Some("startup" | "periodic")) {
            let previous = &record["source_signature"];
            if previous.is_object() {
                // A malformed historical signature must not suppress a new backup.
                return Ok(automatic_signature(previous).is_ok_and(|v| v == current));
            }
        }
    }
    Ok(false)
}

/// Return names only, never delete files. A pending restore archive displaces
/// the oldest of the seven most recent validated archives if necessary.
pub fn retention_plan(
    records: &[Value],
    pinned_name: Option<&str>,
) -> Result<(Vec<String>, Vec<String>)> {
    let sorted = sorted_records(records)?;
    let names = sorted
        .iter()
        .map(|r| r["name"].as_str().unwrap())
        .collect::<Vec<_>>();
    let mut keep = names.iter().copied().take(MAX_BACKUPS).collect::<Vec<_>>();
    if names.len() > MAX_BACKUPS {
        if let Some(pinned) = pinned_name {
            if let Some(&known) = names.iter().find(|name| **name == pinned) {
                if !keep.contains(&known) {
                    keep[MAX_BACKUPS - 1] = known;
                }
            }
        }
    }
    let pruned = names
        .into_iter()
        .filter(|name| !keep.contains(name))
        .map(str::to_owned)
        .collect();
    Ok((keep.into_iter().map(str::to_owned).collect(), pruned))
}

pub fn evaluate(input: &Value) -> Result<Value> {
    let records = input["backups"]
        .as_array()
        .ok_or("missing backup records")?;
    let requested = input["skip_if_unchanged"]
        .as_bool()
        .ok_or("missing skip flag")?;
    let skip = should_skip(records, &input["current_signature"], requested)?;
    let (keep, prune) = retention_plan(records, input["pinned_name"].as_str())?;
    Ok(json!({"skip":skip,"keep":keep,"prune":prune}))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn records(n: usize) -> Vec<Value> {
        (0..n)
            .map(|i| {
                json!({"name":format!("db_{i}.zip"),
            "created_at":format!("2026-12-08T12:00:{i:02}+00:00"),
            "reason":"periodic","source_signature":{"databases":[]}})
            })
            .collect()
    }
    #[test]
    fn keeps_seven_and_pins_old_restore() {
        let r = records(10);
        let (keep, prune) = retention_plan(&r, Some("db_0.zip")).unwrap();
        assert_eq!(
            keep,
            ["db_9.zip", "db_8.zip", "db_7.zip", "db_6.zip", "db_5.zip", "db_4.zip", "db_0.zip"]
        );
        assert_eq!(prune, ["db_3.zip", "db_2.zip", "db_1.zip"]);
    }
    #[test]
    fn under_limit_and_unknown_pin() {
        let (keep, prune) = retention_plan(&records(3), Some("db_unknown.zip")).unwrap();
        assert_eq!(keep.len(), 3);
        assert!(prune.is_empty());
    }
    #[test]
    fn diagnostic_only_changes_are_ignored_but_manual_cannot_replace_baseline() {
        let mut r = records(2);
        r[1]["reason"] = json!("manual");
        r[1]["source_signature"] =
            json!({"databases":[{"path":"projects.sqlite3","db":{"size":9}}]});
        let current = json!({"databases":[{"path":"diagnostics.sqlite3","db":{"size":100}}]});
        assert!(should_skip(&r, &current, true).unwrap());
        assert!(!should_skip(&r, &current, false).unwrap());
        assert!(!should_skip(&r, &r[1]["source_signature"], true).unwrap());
    }
    #[test]
    fn latest_automatic_signature_and_wal_changes() {
        let mut r = records(3);
        let s =
            json!({"databases":[{"path":"projects.sqlite3","db":{"size":10},"wal":{"size":20}}]});
        r[2]["source_signature"] = s.clone();
        assert!(should_skip(&r, &s, true).unwrap());
        let mut changed = s.clone();
        changed["databases"][0]["wal"]["size"] = json!(21);
        assert!(!should_skip(&r, &changed, true).unwrap());
        r[2]["source_signature"] = Value::Null;
        r[1]["source_signature"] = s.clone();
        assert!(should_skip(&r, &s, true).unwrap());
    }
    #[test]
    fn stable_ties_and_collisions() {
        let mut r = records(8);
        for item in &mut r {
            item["created_at"] = json!("same");
        }
        assert_eq!(retention_plan(&r, None).unwrap().1, ["db_7.zip"]);
        r[1]["name"] = json!("db_0.zip");
        assert!(retention_plan(&r, None).is_err());
    }
}
