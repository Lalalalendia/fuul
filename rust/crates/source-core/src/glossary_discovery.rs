//! Source-grounded glossary discovery and canonization. No persistence or API calls.
use crate::{
    book_text::{trim, Result},
    translation_unicode::{is_cjk, is_word, nfkc, normalize_key},
};
use regex::{Regex, RegexBuilder};
use serde::de::{self, MapAccess, Visitor};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    fmt,
    sync::OnceLock,
};
pub type OrderedObject = Vec<(String, Value)>;
fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn put<T>(out: &mut Vec<(String, T)>, key: String, value: T) {
    if let Some((_, old)) = out.iter_mut().find(|(k, _)| *k == key) {
        *old = value;
    } else {
        out.push((key, value));
    }
}
/// Preserve provider order: limits must not depend on BTreeMap key sorting.
pub fn parse_object(raw: &str) -> Result<OrderedObject> {
    struct Ordered;
    impl<'de> Visitor<'de> for Ordered {
        type Value = OrderedObject;
        fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
            f.write_str("JSON object")
        }
        fn visit_map<A: MapAccess<'de>>(
            self,
            mut map: A,
        ) -> std::result::Result<Self::Value, A::Error> {
            let mut values = Vec::new();
            while let Some((key, value)) = map.next_entry::<String, Value>()? {
                put(&mut values, key, value);
            }
            Ok(values)
        }
    }
    let mut d = serde_json::Deserializer::from_str(raw);
    let v = de::Deserializer::deserialize_map(&mut d, Ordered)?;
    d.end()?;
    Ok(v)
}
pub fn source_key(s: &str) -> String {
    normalize_key(s)
}
fn contains_normalized(text: &str, key: &str) -> bool {
    if text.is_empty() || key.is_empty() {
        return false;
    }
    if key.chars().any(is_cjk) {
        return text.contains(key);
    }
    let left = key.chars().next().is_some_and(is_word);
    let right = key.chars().next_back().is_some_and(is_word);
    // Python re.IGNORECASE uses simple case equivalences rather than full fold.
    let Ok(regex) = RegexBuilder::new(&regex::escape(key))
        .case_insensitive(true)
        .build()
    else {
        return false;
    };
    let mut at = 0;
    while let Some(m) = regex.find_at(text, at) {
        let l = !left || !text[..m.start()].chars().next_back().is_some_and(is_word);
        let r = !right || !text[m.end()..].chars().next().is_some_and(is_word);
        if l && r {
            return true;
        }
        if let Some(c) = text[m.start()..].chars().next() {
            at = m.start() + c.len_utf8();
        } else {
            break;
        }
    }
    false
}
pub fn exact_contains(text: &str, key: &str) -> bool {
    contains_normalized(&nfkc(text), &nfkc(key))
}
fn selected<'a>(terms: impl Iterator<Item = &'a str>, documents: &[Value]) -> Vec<String> {
    let source = nfkc(
        &documents
            .iter()
            .map(|d| field(d, "text"))
            .collect::<Vec<_>>()
            .join("\n"),
    );
    let mut seen = HashSet::new();
    let mut result = Vec::new();
    for term in terms {
        let term = trim(term);
        let norm = normalize_key(term);
        if !term.is_empty() && !seen.contains(&norm) && contains_normalized(&source, &nfkc(term)) {
            seen.insert(norm);
            result.push(term.to_owned());
        }
    }
    result
}
pub fn known_non_terms(non_terms: &[Value], documents: &[Value]) -> Vec<String> {
    selected(non_terms.iter().filter_map(Value::as_str), documents)
}
pub fn known_terms(glossary: &[Value], documents: &[Value]) -> Vec<String> {
    selected(
        glossary
            .iter()
            .filter(|v| v.is_object() && trim(field(v, "authority")).to_lowercase() != "advisory")
            .map(|v| field(v, "original")),
        documents,
    )
}
fn rejected(original: &str, reason: &str) -> Value {
    json!({"original":original,"reason":reason})
}
pub fn validate_discovery(
    payload: &OrderedObject,
    documents: &[Value],
) -> (Vec<Value>, Vec<Value>) {
    let (mut valid, mut rejects) = (Vec::new(), Vec::new());
    for (original, value) in payload {
        let reason = if original.is_empty() || trim(original) != original {
            "некорректный exact source key"
        } else if !value.is_object() {
            "candidate value не является объектом"
        } else {
            ""
        };
        if !reason.is_empty() {
            rejects.push(rejected(original, reason));
            continue;
        }
        let raw = value
            .get("type")
            .filter(|v| {
                !v.is_null()
                    && v.as_str() != Some("")
                    && v.as_bool() != Some(false)
                    && v.as_i64() != Some(0)
            })
            .unwrap_or(&value["entity_type"]);
        let kind = raw.as_str().map(trim).unwrap_or("");
        let evidence = field(value, "evidence");
        let reason = if kind.is_empty() {
            "отсутствует type"
        } else if evidence.is_empty() {
            "отсутствует evidence"
        } else if !evidence.contains(original) {
            "evidence не содержит exact source key"
        } else {
            ""
        };
        if !reason.is_empty() {
            rejects.push(rejected(original, reason));
            continue;
        }
        let matched = documents.iter().find_map(|doc| {
            let text = field(doc, "text");
            text.find(evidence).map(|pos| {
                (
                    doc.get("chapter").cloned().unwrap_or(json!("")),
                    text[..pos].chars().count(),
                )
            })
        });
        if let Some((chapter, start)) = matched {
            valid.push(json!({"original":original,"type":kind,"evidence":evidence,"chapter_path":chapter,"evidence_start":start,"evidence_end":start+evidence.chars().count()}));
        } else {
            rejects.push(rejected(original, "evidence отсутствует в source"));
        }
    }
    (valid, rejects)
}
pub fn partition(
    candidates: &[Value],
    glossary: &[Value],
    non_terms: &[Value],
) -> (Vec<Value>, Vec<Value>, Vec<Value>) {
    let existing = glossary
        .iter()
        .filter(|v| {
            !field(v, "original").is_empty()
                && trim(field(v, "authority")).to_lowercase() != "advisory"
        })
        .map(|v| normalize_key(field(v, "original")))
        .collect::<HashSet<_>>();
    let non = non_terms
        .iter()
        .filter_map(Value::as_str)
        .map(normalize_key)
        .filter(|s| !s.is_empty())
        .collect::<HashSet<_>>();
    let (mut old, mut new, mut skipped) = (Vec::new(), Vec::new(), Vec::new());
    for c in candidates {
        let key = normalize_key(field(c, "original"));
        if existing.contains(&key) {
            old.push(c.clone());
        } else if non.contains(&key) {
            skipped.push(c.clone());
        } else {
            new.push(c.clone());
        }
    }
    (old, new, skipped)
}
pub fn select(
    candidates: &[Value],
    glossary: &[Value],
    mode: &str,
    limit: i64,
    non_terms: &[Value],
) -> (Vec<Value>, Value) {
    let (old, new, skipped) = partition(candidates, glossary, non_terms);
    let limited = if limit > 0 {
        new.len().min(limit as usize)
    } else {
        new.len()
    };
    let stats = json!({"existing_discovered":old.len(),"new_discovered":new.len(),"skipped_existing":if mode=="supplement"{old.len()}else{0},"skipped_non_terms":skipped.len(),"truncated_new":new.len()-limited});
    let mut result = if mode == "supplement" {
        Vec::new()
    } else {
        old
    };
    result.extend(new.into_iter().take(limited));
    (result, stats)
}
fn quoted(s: &str) -> String {
    serde_json::to_string(s).expect("serializable string")
}
fn indent(s: &str, n: usize) -> String {
    let prefix = " ".repeat(n);
    s.lines()
        .map(|l| format!("{prefix}{l}"))
        .collect::<Vec<_>>()
        .join("\n")
}
fn object(fields: &[(String, String)]) -> String {
    if fields.is_empty() {
        return "{}".into();
    }
    let lines = fields
        .iter()
        .map(|(key, value)| format!("{}: {}", quoted(key), value))
        .map(|s| indent(&s, 2))
        .collect::<Vec<_>>();
    format!("{{\n{}\n}}", lines.join(",\n"))
}
fn array(entries: &[String]) -> String {
    if entries.is_empty() {
        "[]".into()
    } else {
        format!(
            "[\n{}\n]",
            entries
                .iter()
                .map(|s| indent(s, 2))
                .collect::<Vec<_>>()
                .join(",\n")
        )
    }
}
/// Original insertion and field order preserved in the actual model prompt.
pub fn canonization_target(candidates: &[Value]) -> Result<String> {
    let mut result = Vec::new();
    for c in candidates {
        let original = c["original"].as_str().ok_or("missing original")?;
        let mut fields = Vec::new();
        for (out, in_key) in [
            ("type", "type"),
            ("evidence", "evidence"),
            ("chapter", "chapter_path"),
        ] {
            let value = c.get(in_key).ok_or("missing primary evidence field")?;
            fields.push((out.to_owned(), serde_json::to_string(value)?));
        }
        let mut contexts = Vec::new();
        if let Some(items) = c["additional_evidence"].as_array() {
            for ctx in items {
                if !ctx.is_object() {
                    continue;
                }
                let evidence = trim(field(ctx, "evidence"));
                if evidence.is_empty() {
                    continue;
                }
                contexts.push(object(&[
                    ("type".into(), quoted(field(ctx, "type"))),
                    ("evidence".into(), quoted(evidence)),
                    ("chapter".into(), quoted(field(ctx, "chapter_path"))),
                ]));
                if contexts.len() == 2 {
                    break;
                }
            }
        }
        if !contexts.is_empty() {
            fields.push(("additional_contexts".into(), array(&contexts)));
        }
        put(&mut result, original.to_owned(), object(&fields));
    }
    Ok(object(&result))
}
pub fn validate_canonization(
    payload: &OrderedObject,
    candidates: &[Value],
    force: bool,
) -> (Vec<Value>, Vec<Value>) {
    static CYRILLIC: OnceLock<Regex> = OnceLock::new();
    let cyrillic = CYRILLIC.get_or_init(|| Regex::new(r"[а-яА-ЯёЁ]").unwrap());
    let allowed = candidates
        .iter()
        .map(|c| field(c, "original"))
        .collect::<HashSet<_>>();
    let (mut valid, mut rejects) = (Vec::new(), Vec::new());
    for (original, v) in payload {
        if !allowed.contains(original.as_str()) {
            rejects.push(rejected(original, "ключ не прошел discovery"));
            continue;
        }
        if !v.is_object() {
            rejects.push(rejected(
                original,
                "canonization value не является объектом",
            ));
            continue;
        }
        let raw = v
            .get("rus")
            .filter(|x| !x.is_null())
            .unwrap_or(&v["translation"]);
        let rus = raw.as_str().map(trim).unwrap_or("");
        if rus.is_empty() {
            rejects.push(rejected(original, "rus должен быть непустой строкой"));
            continue;
        }
        let note = &v["note"];
        let note = if note.is_null() {
            Some("")
        } else {
            note.as_str()
        };
        let Some(note) = note else {
            rejects.push(rejected(original, "note должен быть строкой"));
            continue;
        };
        let rus = rus.replace('—', "–");
        let note = trim(note).replace('—', "–");
        if !force && !cyrillic.is_match(&rus) && !cyrillic.is_match(&note) {
            rejects.push(rejected(original, "нет русского canonical output"));
            continue;
        }
        valid.push(json!({"original":original,"rus":rus,"note":note}));
    }
    (valid, rejects)
}
/// Original aggregator uses lower(), not NFKC/casefold.
pub fn merge(initial: &[Value], db: &[Value], mode: &str) -> Vec<Value> {
    let mut out = initial.to_vec();
    if mode == "accumulate" {
        out.extend_from_slice(db);
        return out;
    }
    let key = |v: &Value| trim(field(v, "original")).to_lowercase();
    if mode == "supplement" {
        let mut seen = initial
            .iter()
            .filter(|v| !field(v, "original").is_empty())
            .map(key)
            .collect::<HashSet<_>>();
        for row in db {
            let k = key(row);
            if !k.is_empty() && seen.insert(k) {
                out.push(row.clone());
            }
        }
    } else if mode == "update" {
        let mut merged = Vec::new();
        let mut positions = HashMap::<String, usize>::new();
        for row in initial
            .iter()
            .chain(db.iter())
            .filter(|v| !field(v, "original").is_empty())
        {
            let k = key(row);
            if let Some(&i) = positions.get(&k) {
                merged[i] = row.clone();
            } else {
                positions.insert(k, merged.len());
                merged.push(row.clone());
            }
        }
        out = merged;
    }
    out
}
