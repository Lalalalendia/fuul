//! Advisory scheduling estimate for one model and explicit saved key selection.
use fuul_storage_core::Result;
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BatchRequest {
    pub model_id: String,
    pub chapters: Vec<i64>,
    pub selected_keys: Vec<String>,
    pub max_workers: usize,
}

#[derive(Clone)]
struct Capacity {
    hash: String,
    remaining: u64,
}

fn hash(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn validate(request: &BatchRequest) -> Result<()> {
    if request.model_id.is_empty()
        || request.model_id.len() > 128
        || !(1..=32).contains(&request.chapters.len())
        || !(1..=128).contains(&request.selected_keys.len())
        || !(1..=8).contains(&request.max_workers)
        || request.chapters[0] <= 0
        || request.chapters.windows(2).any(|pair| pair[0] >= pair[1])
    {
        return Err("invalid batch review request".into());
    }
    let mut seen = BTreeSet::new();
    if request
        .selected_keys
        .iter()
        .any(|key| !hash(key) || !seen.insert(key))
    {
        return Err("invalid or duplicate selected key identifier".into());
    }
    Ok(())
}

fn capacities(request: &BatchRequest, review: &Value) -> Result<(Vec<Capacity>, Vec<Value>)> {
    if review["status"] != "LOCAL_KEY_REVIEW" || review["production_authority"] != false {
        return Err("invalid local key review snapshot".into());
    }
    let rows = review["keys"].as_array().ok_or("missing reviewed keys")?;
    let mut indexed = BTreeMap::new();
    for row in rows {
        let id = row["key_sha256"].as_str().ok_or("invalid reviewed key")?;
        if !hash(id) || indexed.insert(id, row).is_some() {
            return Err("invalid or duplicate reviewed key".into());
        }
    }
    let mut keys = Vec::new();
    let mut excluded = Vec::new();
    for id in &request.selected_keys {
        let row = indexed.get(id.as_str()).ok_or("selected key unavailable")?;
        let budget = row["models"]
            .get(&request.model_id)
            .ok_or("selected model unavailable")?;
        let remaining = budget["remaining"].as_u64();
        let reason = if row["auth"] == "rejected" || budget["eligible"] != true {
            Some("UNAVAILABLE")
        } else if remaining == Some(0) {
            Some("EXHAUSTED")
        } else if remaining.is_none() || budget["history_pending"] != false {
            Some("UNKNOWN_CAPACITY")
        } else {
            None
        };
        if let Some(reason) = reason {
            excluded.push(json!({"key_sha256":id,"reason":reason}));
        } else if let Some(remaining) = remaining {
            keys.push(Capacity {
                hash: id.clone(),
                remaining,
            });
        }
    }
    Ok((keys, excluded))
}

fn allocate(keys: &mut [Capacity], chapters: &[i64], max_workers: usize) -> (Vec<Value>, usize) {
    let mut waves = Vec::new();
    let mut assigned = 0;
    while assigned < chapters.len() {
        keys.sort_by(|a, b| {
            b.remaining
                .cmp(&a.remaining)
                .then_with(|| a.hash.cmp(&b.hash))
        });
        let mut wave = Vec::new();
        for key in keys.iter_mut().take(max_workers) {
            if key.remaining == 0 || assigned == chapters.len() {
                break;
            }
            key.remaining -= 1;
            wave.push(json!({
                "chapter_index":chapters[assigned],"key_sha256":key.hash,
                "estimated_primary_requests":1
            }));
            assigned += 1;
        }
        if wave.is_empty() {
            break;
        }
        waves.push(json!({"wave":waves.len()+1,"assignments":wave}));
    }
    (waves, assigned)
}

/// Not a reservation. The real Session/KeyPool/ledger must admit every request.
pub fn plan_batch(request: &BatchRequest, review: &Value) -> Result<Value> {
    validate(request)?;
    let (mut keys, excluded) = capacities(request, review)?;
    let (waves, assigned) = allocate(&mut keys, &request.chapters, request.max_workers);
    let peak = waves
        .iter()
        .filter_map(|wave| wave["assignments"].as_array().map(Vec::len))
        .max()
        .unwrap_or(0);
    Ok(json!({
        "status":"LOCAL_BATCH_KEY_REVIEW","production_authority":false,"reservation":false,
        "model_id":request.model_id,"max_workers":request.max_workers,
        "estimated_peak_workers":peak,"assigned":assigned,"total":request.chapters.len(),
        "waves":waves,"pending":&request.chapters[assigned..],"excluded":excluded
    }))
}

#[cfg(test)]
mod tests;
