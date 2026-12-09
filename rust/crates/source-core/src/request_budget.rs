//! Pure durable debt identity, budgeted greedy request packing and fair
//! admission. No queue claims, network calls or automatic spending.
use crate::{
    book_text::Result,
    chapter_context::{field, list, sha, string, truthy},
};
use serde_json::{json, Value};
fn n(v: &Value, k: &str, d: i64) -> i64 {
    v[k].as_i64().unwrap_or(d)
}
fn f(v: &Value, k: &str, d: f64) -> f64 {
    v[k].as_f64().filter(|n| n.is_finite()).unwrap_or(d)
}
fn chars(s: &str) -> i64 {
    s.chars().count() as i64
}
pub fn fair(hard: i64, instances: i64, active: i64) -> i64 {
    let hard = hard.max(1);
    let instances = instances.max(1);
    if instances <= 1 || active <= 0 {
        hard
    } else {
        hard.min(active / instances + i64::from(active % instances != 0))
            .max(1)
    }
}
pub fn scope_hash(parent: &str, job: &str, chapter: &str, payload: &Value) -> String {
    sha(&json!({"parent_task_id":parent,"job_id":job,"chapter_id":chapter,"atom_ids":list(&payload["atom_ids"]).iter().map(string).collect::<Vec<_>>(),"source_hashes":list(&payload["source_texts"]).iter().map(|v|sha(&string(v))).collect::<Vec<_>>()}).to_string())
}
pub fn debt_item(row: &Value, now: f64) -> Result<Value> {
    let mut payload = if row["payload"].is_object() {
        row["payload"].clone()
    } else {
        serde_json::from_str(
            if let Some(s) = row["payload_json"].as_str().filter(|s| !s.is_empty()) {
                s
            } else {
                "{}"
            },
        )?
    };
    if !payload.is_object() {
        return Err("invalid debt payload".into());
    }
    let job = field(row, "job_id");
    let chapter = field(row, "chapter_path");
    let hash = scope_hash(&field(row, "parent_task_id"), &job, &chapter, &payload);
    let stored = field(&payload, "scope_hash");
    if !stored.is_empty() && stored != hash {
        return Err("INTERNAL_SCOPE_MISMATCH: durable debt scope hash corrupted".into());
    }
    payload["scope_version"] = json!(1);
    payload["scope_hash"] = json!(hash);
    let source = list(&payload["source_texts"])
        .iter()
        .map(|v| chars(&string(v)))
        .sum::<i64>();
    let translation = chars(&field(&payload, "current_translation"));
    let count = list(&payload["atom_ids"]).len() as i64;
    let kind = field(row, "debt_kind");
    let id = field(row, "debt_id");
    if kind.is_empty() || id.is_empty() {
        return Err("missing debt identity".into());
    }
    let source_chars = if row.get("source_chars").is_some() {
        n(row, "source_chars", 0).max(0)
    } else {
        source + translation
    };
    let expected = match kind.as_str() {
        "alignment" => translation + count * 128,
        "missing" if truthy(&payload["missing_window_expanded"]) => {
            translation + source * 2 + count * 96
        }
        _ => source * 2 + count * 96,
    }
    .max(256);
    let created = f(row, "created_at", now);
    let created = if created == 0.0 { now } else { created };
    Ok(
        json!({"work_id":id,"kind":kind,"job_id":if job.is_empty(){id}else{job},"chapter_id":chapter,"payload":payload,"source_chars":source_chars,"expected_output_chars":expected,"atom_count":count,"closes_parent":truthy(&row["closes_parent"]),"age_seconds":(now-created).max(0.0)}),
    )
}
pub fn work_value(item: &Value) -> f64 {
    let base = (list(&item["payload"]["atom_ids"]).len() as f64).max(1.0);
    let completion = if truthy(&item["closes_parent"]) {
        8.0
    } else {
        0.0
    };
    (base + completion + (f(item, "age_seconds", 0.0) / 300.0).min(4.0))
        * if item["kind"] == "alignment" {
            1.5
        } else {
            1.0
        }
}
fn pack(id: String, kind: &str, items: Vec<Value>) -> Value {
    let source = items.iter().map(|v| n(v, "source_chars", 0)).sum::<i64>();
    let output = items
        .iter()
        .map(|v| n(v, "expected_output_chars", 0))
        .sum::<i64>();
    json!({"pack_id":id,"kind":kind,"items":items,"source_chars":source,"expected_output_chars":output})
}
pub fn pack_items(items: &[Value], budget: &Value, prefix: &str) -> Result<Vec<Value>> {
    for item in items {
        for k in ["source_chars", "expected_output_chars", "atom_count"] {
            if n(item, k, 0) < 0 {
                return Err("negative request budget".into());
            }
        }
        if field(item, "work_id").is_empty() || field(item, "kind").is_empty() {
            return Err("missing work item identity".into());
        }
    }
    let mut ordered = items.to_vec();
    ordered.sort_by(|a, b| {
        work_value(b)
            .total_cmp(&work_value(a))
            .then_with(|| n(a, "source_chars", 0).cmp(&n(b, "source_chars", 0)))
            .then_with(|| field(a, "work_id").cmp(&field(b, "work_id")))
    });
    let (jobs, source, output, atoms) = (
        n(budget, "max_jobs", 24),
        n(budget, "max_source_chars", 12000),
        n(budget, "max_expected_output_chars", 18000),
        n(budget, "max_atoms", 80),
    );
    let mut packs: Vec<Value> = Vec::new();
    for item in ordered {
        let next_source = n(&item, "source_chars", 0);
        let next_output = n(&item, "expected_output_chars", 0);
        let next_atoms = n(&item, "atom_count", 0);
        let mut placed = false;
        for p in &mut packs {
            let count = list(&p["items"])
                .iter()
                .map(|v| n(v, "atom_count", 0).max(0) as i128)
                .sum::<i128>();
            if p["kind"] != item["kind"]
                || list(&p["items"]).len() as i64 >= jobs
                || n(p, "source_chars", 0) as i128 + next_source as i128 > source as i128
                || n(p, "expected_output_chars", 0) as i128 + next_output as i128 > output as i128
                || (atoms > 0 && count + next_atoms as i128 > atoms as i128)
            {
                continue;
            }
            p["source_chars"] = json!(n(p, "source_chars", 0) + next_source);
            p["expected_output_chars"] = json!(n(p, "expected_output_chars", 0) + next_output);
            p["items"]
                .as_array_mut()
                .expect("pack array")
                .push(item.clone());
            placed = true;
            break;
        }
        if !placed {
            let kind = field(&item, "kind");
            packs.push(pack(
                format!("{prefix}-{:04}", packs.len()),
                &kind,
                vec![item],
            ));
        }
    }
    Ok(packs)
}
pub fn split_pack(value: &Value, left: &str, right: &str) -> Vec<Value> {
    let items = list(&value["items"]);
    if items.len() <= 1 {
        return Vec::new();
    }
    let m = (items.len() / 2).max(1);
    let id = field(value, "pack_id");
    let kind = field(value, "kind");
    vec![
        pack(format!("{id}-{left}"), &kind, items[..m].to_vec()),
        pack(format!("{id}-{right}"), &kind, items[m..].to_vec()),
    ]
}

fn ceil_cost(value: i64, cap: i64) -> i64 {
    let value = value.max(0);
    let cap = cap.max(1);
    value / cap + i64::from(value % cap != 0)
}

/// An estimate only: actual starts must still pass the durable RPD ledger.
pub fn repair_runway(count: i64, chars: i64, budget: &Value, kinds: &Value, costs: &Value) -> i64 {
    if count <= 0 {
        return 0;
    }
    let jobs = n(budget, "max_jobs", 24);
    let max_chars = n(budget, "max_source_chars", 12000);
    let mut total = 0_i64;
    if let Some(kinds) = kinds.as_object() {
        for (kind, count) in kinds {
            let count = count.as_i64().unwrap_or(0);
            if count > 0 {
                let chars = costs[kind].as_i64().unwrap_or(0);
                total = total.saturating_add(
                    ceil_cost(count, jobs)
                        .max(ceil_cost(chars, max_chars))
                        .max(1),
                );
            }
        }
    }
    if total > 0 {
        total
    } else {
        ceil_cost(count, jobs)
            .max(ceil_cost(chars, max_chars))
            .max(1)
    }
}
