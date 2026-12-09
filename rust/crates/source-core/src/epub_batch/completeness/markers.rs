//! Frozen Python marker parser and deterministic sequence salvage.
//! Numeric source IDs fit in six digits; lenient target IDs fit in twelve.
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::HashMap, sync::OnceLock};

pub(super) struct Envelope {
    pub id: u64,
    pub hash: Option<String>,
    pub fragment: String,
}

struct Patterns {
    strict: Regex,
    lenient: Regex,
    adjacent: Regex,
    hash: Regex,
    leading: Regex,
    trailing: Regex,
}

fn patterns() -> &'static Patterns {
    static RE: OnceLock<Patterns> = OnceLock::new();
    RE.get_or_init(|| Patterns {
        strict: Regex::new(r"<!--\s*TSEG_(\d{6})\s*-->").unwrap(),
        lenient: Regex::new(r"(?i)(?:<!--\s*)?TSEG_(\d{1,12})(?:\s*-->)?").unwrap(),
        adjacent: Regex::new(r"(?i)^\s*(?:<!--\s*)?TSRC_([0-9a-f]{12})(?:\s*-->)?").unwrap(),
        hash: Regex::new(r"(?i)(?:<!--\s*)?TSRC_([0-9a-f]{12})(?:\s*-->)?").unwrap(),
        leading: Regex::new(r"^\s*(?:--\s*>|-->|>)\s*").unwrap(),
        trailing: Regex::new(r"\s*(?:<!--|<!-+)\s*$").unwrap(),
    })
}

pub(super) fn parse(html: &str, strict: bool) -> Option<Vec<Envelope>> {
    let p = patterns();
    let re = if strict { &p.strict } else { &p.lenient };
    let matches = re.captures_iter(html).collect::<Vec<_>>();
    matches
        .iter()
        .enumerate()
        .map(|(i, m)| {
            let id = m[1].parse().ok()?;
            let start = m.get(0)?.end();
            let end = matches
                .get(i + 1)
                .and_then(|next| next.get(0))
                .map_or(html.len(), |next| next.start());
            let raw = &html[start..end];
            let hash = p.adjacent.captures(raw).map(|h| h[1].to_lowercase());
            let fragment = if strict {
                raw.to_owned()
            } else {
                let cleaned = p.leading.replacen(raw, 1, "");
                let cleaned = p.hash.replacen(&cleaned, 1, "");
                p.trailing.replacen(&cleaned, 1, "").into_owned()
            };
            Some(Envelope { id, hash, fragment })
        })
        .collect()
}

fn supports(expected: &[Envelope], actual: &[Envelope], proposed: &[u64]) -> bool {
    let hashes: HashMap<_, _> = expected.iter().map(|r| (r.id, &r.hash)).collect();
    actual
        .iter()
        .zip(proposed)
        .all(|(r, id)| r.hash.is_none() || hashes.get(id).is_some_and(|h| *h == &r.hash))
}

fn by_hash(expected: &[Envelope], actual: &[Envelope]) -> Option<Vec<u64>> {
    // A duplicated source hash is never proof of a unique unit.
    let mut index: HashMap<&str, Option<usize>> = HashMap::new();
    for (position, row) in expected.iter().enumerate() {
        if let Some(h) = &row.hash {
            index
                .entry(h.as_str())
                .and_modify(|v| *v = None)
                .or_insert(Some(position));
        }
    }
    let positions = actual
        .iter()
        .map(|r| index.get(r.hash.as_deref()?).copied().flatten())
        .collect::<Option<Vec<_>>>()?;
    if positions.is_empty() || positions.windows(2).any(|w| w[0] >= w[1]) {
        return None;
    }
    Some(positions.into_iter().map(|i| expected[i].id).collect())
}

fn single_typo(expected: &[u64], actual: &[u64]) -> Option<Vec<u64>> {
    if actual.len() != expected.len() {
        return None;
    }
    let differences = expected
        .iter()
        .zip(actual)
        .enumerate()
        .filter(|(_, (a, b))| a != b)
        .map(|(i, _)| i)
        .collect::<Vec<_>>();
    let [i] = differences.as_slice() else {
        return None;
    };
    if actual.contains(&expected[*i])
        || (expected.contains(&actual[*i])
            && actual.iter().filter(|v| **v == actual[*i]).count() < 2)
    {
        return None;
    }
    let mut corrected = actual.to_vec();
    corrected[*i] = expected[*i];
    Some(corrected)
}

fn affine(expected: &[u64], actual: &[u64]) -> Option<Vec<u64>> {
    if actual.is_empty() || actual.len() > expected.len() || actual[0] != expected[0] {
        return None;
    }
    let offset = |i: usize| actual[i] as i64 - expected[i] as i64;
    let mut start = 0;
    while start < actual.len() {
        let delta = offset(start);
        let mut end = start + 1;
        while end < actual.len() && offset(end) == delta {
            end += 1;
        }
        if delta != 0 && (delta.abs() < 10 || end - start < 3) {
            return None;
        }
        start = end;
    }
    let proposed = expected[..actual.len()].to_vec();
    proposed.windows(2).all(|w| w[0] < w[1]).then_some(proposed)
}

fn apply(actual: &mut [Envelope], corrected: &[u64]) {
    for (row, id) in actual.iter_mut().zip(corrected) {
        row.id = *id;
    }
}

pub(super) fn repair(expected: &[Envelope], actual: &mut [Envelope]) -> bool {
    repair_report(expected, actual).is_some()
}

fn offset_runs(expected: &[u64], actual: &[u64]) -> Vec<Value> {
    let offset = |i: usize| actual[i] as i64 - expected[i] as i64;
    let mut runs = Vec::new();
    let mut start = 0;
    while start < actual.len() {
        let delta = offset(start);
        let mut end = start + 1;
        while end < actual.len() && offset(end) == delta {
            end += 1;
        }
        runs.push(json!({"start":start,"end":end,"offset":delta}));
        start = end;
    }
    runs
}

fn repair_report(expected: &[Envelope], actual: &mut [Envelope]) -> Option<Value> {
    let wanted = expected.iter().map(|row| row.id).collect::<Vec<_>>();
    let observed = actual.iter().map(|row| row.id).collect::<Vec<_>>();
    if observed == wanted {
        let consistent = expected.iter().zip(actual.iter()).all(|(s, t)| {
            t.hash.is_none() || t.hash == s.hash || !expected.iter().any(|e| e.hash == t.hash)
        });
        return consistent.then(|| json!({"kind":"exact","changed":false,"runs":[]}));
    }
    if let Some(corrected) = by_hash(expected, actual) {
        apply(actual, &corrected);
        return Some(json!({"kind":"source_hash","changed":corrected!=observed,"runs":[]}));
    }
    if let Some(corrected) = single_typo(&wanted, &observed) {
        if !supports(expected, actual, &corrected) {
            return None;
        }
        apply(actual, &corrected);
        return Some(json!({"kind":"single_typo","changed":true,"runs":[]}));
    }
    if let Some(corrected) = affine(&wanted, &observed) {
        if supports(expected, actual, &corrected) {
            let changed = corrected != observed;
            apply(actual, &corrected);
            return Some(json!({"kind":if changed {"affine_offset"} else {"exact"},
                "changed":changed,"runs":offset_runs(&wanted,&observed)}));
        }
    }
    None
}

pub(super) fn canonicalize(source: &str, target: &str) -> Option<(String, Value)> {
    let expected = parse(source, true)?;
    let mut actual = parse(target, false)?;
    let report = repair_report(&expected, &mut actual)?;
    if !expected
        .iter()
        .map(|r| r.id)
        .eq(actual.iter().map(|r| r.id))
    {
        return None;
    }
    let mut out = String::new();
    let mut cursor = 0;
    for (m, row) in patterns().lenient.find_iter(target).zip(actual) {
        out.push_str(&target[cursor..m.start()]);
        out.push_str(&format!("<!-- TSEG_{:06} -->", row.id));
        cursor = m.end();
    }
    out.push_str(&target[cursor..]);
    Some((out, report))
}
