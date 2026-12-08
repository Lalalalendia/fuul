//! Explicit fingerprint matching and unambiguous source/remote association.
use super::catalog_model::{field, num, rulate_id, source_identity, Books, Key, Projects};
use std::collections::{BTreeMap, BTreeSet, HashMap};

pub(super) fn links(
    china: &Books,
    projects: &Projects,
) -> (BTreeMap<i64, Key>, BTreeSet<i64>, BTreeSet<Key>) {
    let mut remote: HashMap<i64, BTreeSet<Key>> = HashMap::new();
    for (key, b) in china {
        let rid = rulate_id(field(b, "rulate_url"));
        if rid > 0 {
            remote.entry(rid).or_default().insert(key.clone());
        }
    }
    let mut ambiguous_p = BTreeSet::new();
    let mut ambiguous_b = BTreeSet::new();
    let explicit = explicit_links(china, projects, &mut ambiguous_p, &mut ambiguous_b);
    let reserved = explicit.values().cloned().collect::<BTreeSet<_>>();
    let candidates = candidate_links(
        china,
        projects,
        &remote,
        &explicit,
        &reserved,
        &mut ambiguous_p,
        &mut ambiguous_b,
    );
    let mut counts = BTreeMap::<Key, usize>::new();
    for c in candidates.values() {
        for k in c {
            *counts.entry(k.clone()).or_default() += 1;
        }
    }
    let mut accepted = explicit;
    for (pid, c) in &candidates {
        if c.len() != 1 || ambiguous_p.contains(pid) {
            continue;
        }
        let k = c.first().unwrap();
        if counts[k] != 1 || reserved.contains(k) {
            ambiguous_p.insert(*pid);
            ambiguous_b.insert(k.clone());
        } else {
            accepted.insert(*pid, k.clone());
        }
    }
    for pid in &ambiguous_p {
        if let Some(c) = candidates.get(pid) {
            ambiguous_b.extend(c.iter().cloned());
        }
    }
    (accepted, ambiguous_p, ambiguous_b)
}

fn explicit_links(
    china: &Books,
    projects: &Projects,
    ambiguous_p: &mut BTreeSet<i64>,
    ambiguous_b: &mut BTreeSet<Key>,
) -> BTreeMap<i64, Key> {
    let mut explicit = BTreeMap::new();
    for (pid, p) in projects {
        let l = &p["explicit_link"];
        if !l.is_object() {
            continue;
        }
        let key = (
            field(l, "catalog_kind").to_owned(),
            num(l, "catalog_book_id"),
        );
        let valid = china.get(&key).is_some_and(|b| {
            let rid = rulate_id(field(b, "rulate_url"));
            field(b, "catalog_db_path") == field(l, "catalog_path")
                && field(b, "created_at") == field(l, "catalog_created_at")
                && field(b, "cn_title") == field(l, "catalog_cn_title")
                && (rid == 0 || rid == num(p, "rulate_book_id"))
        });
        if valid {
            explicit.insert(*pid, key);
        } else {
            ambiguous_p.insert(*pid);
            if china.contains_key(&key) {
                ambiguous_b.insert(key);
            }
        }
    }
    explicit
}

fn candidate_links(
    china: &Books,
    projects: &Projects,
    remote: &HashMap<i64, BTreeSet<Key>>,
    explicit: &BTreeMap<i64, Key>,
    reserved: &BTreeSet<Key>,
    ambiguous_p: &mut BTreeSet<i64>,
    ambiguous_b: &mut BTreeSet<Key>,
) -> BTreeMap<i64, BTreeSet<Key>> {
    let mut candidates = BTreeMap::<i64, BTreeSet<Key>>::new();
    for (pid, p) in projects {
        let mut choices = remote
            .get(&num(p, "rulate_book_id"))
            .cloned()
            .unwrap_or_default();
        if let Some(refs) = p["source_refs"].as_array() {
            for r in refs {
                let key = ("full".to_owned(), r[0].as_i64().unwrap_or(0));
                let id = source_identity(r[1].as_str().unwrap_or(""));
                if let Some(b) = china.get(&key) {
                    let identities = b["source_identities"]
                        .as_array()
                        .expect("internal identity list");
                    if !id.is_empty() && identities.iter().any(|x| x.as_str() == Some(id.as_str()))
                    {
                        choices.insert(key);
                    } else if !identities.is_empty() {
                        ambiguous_p.insert(*pid);
                        ambiguous_b.insert(key);
                    }
                }
            }
        }
        if let Some(b) = explicit.get(pid) {
            ambiguous_b.extend(choices.into_iter().filter(|k| k != b));
            continue;
        }
        if choices.len() > 1 || choices.iter().any(|k| reserved.contains(k)) {
            ambiguous_p.insert(*pid);
            ambiguous_b.extend(choices.iter().cloned());
        }
        candidates.insert(*pid, choices);
    }
    candidates
}
