//! Versioned chapter-scoped glossary and prompt context. The caller supplies
//! already prepared visible nodes (never concatenate hidden DOM nodes).
use crate::{
    book_text::{trim, Result},
    chapter_context as c,
    glossary_discovery::OrderedObject,
    glossary_enforcement,
    glossary_matcher::{language_cjk, Matcher},
    translation_unicode::casefold,
};
use serde_json::{json, Value};
use std::collections::HashSet;
fn put(out: &mut OrderedObject, k: String, v: Value) {
    if let Some((_, old)) = out.iter_mut().find(|(key, _)| *key == k) {
        *old = v;
    } else {
        out.push((k, v));
    }
}
pub fn from_list(rows: &[Value]) -> OrderedObject {
    let mut out = Vec::new();
    for row in rows.iter().filter(|v| v.is_object()) {
        let k = c::field(row, "original");
        if !k.is_empty() {
            put(&mut out, k, row.clone());
        }
    }
    out
}
fn provenance(folder: &str) -> Value {
    json!({"kind":"project_version","output_folder":folder,"evidence":null})
}
pub fn apply_versioning(
    base: &OrderedObject,
    versions: &OrderedObject,
    chapters: &[String],
    folder: &str,
) -> Result<OrderedObject> {
    if versions.is_empty() || chapters.is_empty() {
        return Ok(base.clone());
    }
    let mut effective = base
        .iter()
        .map(|(k, v)| {
            (
                k.clone(),
                if v.is_object() {
                    v.clone()
                } else {
                    json!({"original":k,"rus":c::string(v),"note":""})
                },
            )
        })
        .collect::<OrderedObject>();
    let selected = chapters.iter().collect::<HashSet<_>>();
    for (term, rules) in versions {
        if !effective.iter().any(|(k, _)| k == term) {
            effective.push((term.clone(),json!({"original":term,"rus":"","note":"","scope":"project","authority":"required","provenance":provenance(folder)})));
        }
        let base = &mut effective.iter_mut().find(|(k, _)| k == term).unwrap().1;
        let mut applicable = Vec::new();
        let mut covered = HashSet::new();
        for rule in rules.as_array().ok_or("version rules must be array")? {
            let intersection = c::list(&rule["scope"])
                .iter()
                .filter_map(Value::as_str)
                .filter(|p| selected.iter().any(|s| s.as_str() == *p))
                .collect::<Vec<_>>();
            if !intersection.is_empty() {
                applicable.push(&rule["override"]);
                covered.extend(intersection);
            }
        }
        if applicable.is_empty() {
            continue;
        }
        base["scope"] = json!("project");
        base["authority"] = json!("required");
        base["provenance"] = provenance(folder);
        let full = covered.len() == selected.len();
        if full && applicable.len() == 1 {
            let v = applicable[0];
            if c::truthy(&v["rus"]) {
                base["rus"] = v["rus"].clone();
            }
            if let Some(note) = v.get("note") {
                base["note"] = note.clone();
            }
        } else {
            let variant = |v: &Value| -> (String, String) {
                let rus = v.get("rus").unwrap_or(&base["rus"]);
                let note = v.get("note").unwrap_or(&base["note"]);
                (
                    trim(&c::string(rus)).to_owned(),
                    trim(&c::string(note)).to_owned(),
                )
            };
            let mut variants = applicable.iter().map(|v| variant(v)).collect::<Vec<_>>();
            if !full {
                variants.push((
                    trim(&c::field(base, "rus")).to_owned(),
                    trim(&c::field(base, "note")).to_owned(),
                ));
            }
            let mut seen = HashSet::new();
            variants.retain(|v| seen.insert(v.clone()));
            let multiple = variants
                .iter()
                .map(|(rus, _)| rus)
                .collect::<HashSet<_>>()
                .len()
                > 1;
            let formatted = variants
                .into_iter()
                .filter_map(|(rus, note)| {
                    if multiple {
                        Some(if note.is_empty() {
                            rus
                        } else {
                            format!("{rus} ({note})")
                        })
                    } else if !note.is_empty() {
                        Some(note)
                    } else {
                        None
                    }
                })
                .collect::<Vec<_>>();
            if !formatted.is_empty() {
                let suffix = format!(" [VARIANTS]: {}", formatted.join(" || "));
                let note = c::field(base, "note");
                base["note"] = json!(if note.is_empty() {
                    trim(&suffix).to_owned()
                } else {
                    note + &suffix
                });
            }
        }
    }
    Ok(effective)
}
fn entity(note: &str) -> bool {
    let note = casefold(note);
    [
        "персонаж",
        "псевдоним",
        "имя;",
        "божество",
        "type=person",
        "type=alias",
    ]
    .iter()
    .any(|m| note.contains(m))
}
fn entry(original: &str, data: &Value, authority: &str) -> Option<Value> {
    let (target, note) = if data.is_object() {
        (
            c::string(data.get("rus").unwrap_or(&Value::Null)),
            c::string(data.get("note").unwrap_or(&Value::Null)),
        )
    } else {
        (c::string(data), String::new())
    };
    let target = trim(&target);
    let note = trim(&note);
    if target.is_empty() {
        return None;
    }
    let enforcement = glossary_enforcement::infer(
        original,
        note,
        &data["provenance"],
        "",
        &c::field(data, "enforcement"),
    );
    let mut result =
        json!({"s":original,"t":target,"authority":authority,"enforcement":enforcement});
    if !note.is_empty() {
        result["i"] = json!(note);
    }
    if data.is_object() {
        result["scope"] = json!(c::or_string(
            &data["scope"],
            if authority == "required" {
                "project"
            } else {
                "global"
            }
        ));
        if data["provenance"].is_object() {
            result["provenance"] = data["provenance"].clone();
        }
    }
    Some(result)
}
fn authority(base: &OrderedObject, provided: &Value) -> Value {
    if provided.is_object() && c::truthy(&provided["status"]) {
        provided.clone()
    } else if provided.as_str().is_some_and(|s| !s.is_empty()) {
        json!({"status":provided,"source":"legacy_status"})
    } else {
        json!({"status":if base.is_empty(){"EMPTY_EXPECTED"}else{"READY"},"entry_count":base.len(),"source":"legacy_context"})
    }
}
fn effective(
    base: &OrderedObject,
    versions: &OrderedObject,
    chapters: &[String],
    folder: &str,
    auth: &Value,
) -> Result<OrderedObject> {
    if !matches!(
        auth["status"].as_str(),
        Some("READY" | "READY_WITH_WARNINGS")
    ) {
        return Ok(Vec::new());
    }
    let mut rows = apply_versioning(base, versions, chapters, folder)?;
    let unresolved = c::list(&auth["unresolved_target_keys"])
        .iter()
        .filter_map(Value::as_str)
        .collect::<HashSet<_>>();
    rows.retain(|(k, _)| !unresolved.contains(k.as_str()));
    Ok(rows)
}
pub struct Scope<'a> {
    pub glossary: &'a OrderedObject,
    pub versions: &'a OrderedObject,
    pub folder: &'a str,
    pub authority: &'a Value,
    pub snapshots: &'a Value,
    pub chapter_context_enabled: bool,
    pub chapters: &'a [String],
    pub nodes: &'a [String],
    pub advisory_limit: i64,
}
/// Reuse the compiled matcher when it covers all effective keys. A version
/// adding a new term needs a new matcher; target-only changes do not.
pub fn compile(scope: &Scope<'_>, cached: Option<&Matcher>) -> Result<Value> {
    let auth = authority(scope.glossary, scope.authority);
    let status = c::or_string(&auth["status"], "EMPTY_EXPECTED");
    let rows = effective(
        scope.glossary,
        scope.versions,
        scope.chapters,
        scope.folder,
        &auth,
    )?;
    let snapshots = if scope.chapter_context_enabled {
        scope
            .chapters
            .iter()
            .filter_map(|p| scope.snapshots.get(c::path(p)))
            .filter(|s| s.is_object())
            .cloned()
            .collect::<Vec<_>>()
    } else {
        Vec::new()
    };
    let (mut required, mut session, mut advisory, mut catalog, mut conflicts) =
        (Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new());
    if !rows.is_empty() {
        let rebuilt;
        let matcher = if let Some(m) = cached.filter(|m| m.covers(rows.iter().map(|(k, _)| k))) {
            m
        } else {
            rebuilt = Matcher::new(rows.iter().map(|(k, _)| k.clone()));
            &rebuilt
        };
        let keys = matcher.exact(scope.nodes);
        let mut matched = rows
            .iter()
            .filter(|(k, _)| keys.contains(k))
            .collect::<Vec<_>>();
        matched.sort_by(|(a, _), (b, _)| (casefold(a), a).cmp(&(casefold(b), b)));
        for (original, data) in matched {
            let a = c::or_string(&data["authority"], "required");
            if let Some(e) = entry(original, data, &a) {
                match a.as_str() {
                    "advisory" => advisory.push(e),
                    "session_canonical" => session.push(e),
                    _ => required.push(e),
                }
            }
        }
        if scope.advisory_limit >= 0 {
            advisory.truncate(scope.advisory_limit as usize);
        }
        for (original, data) in &rows {
            if data.is_object()
                && c::or_string(&data["authority"], "required") != "advisory"
                && entity(&c::field(data, "note"))
            {
                if let Some(e) = entry(original, data, "required") {
                    catalog.push(e);
                }
            }
        }
        for snapshot in &snapshots {
            let chapter = c::path(&c::field(snapshot, "chapter_path"));
            let chapters = if chapter.is_empty() {
                Vec::new()
            } else {
                vec![chapter.clone()]
            };
            let single = effective(
                scope.glossary,
                scope.versions,
                &chapters,
                scope.folder,
                &auth,
            )?;
            conflicts.extend(c::conflicts(snapshot, &single, &chapter));
        }
        let terms = conflicts
            .iter()
            .flat_map(|x| c::list(&x["glossary_evidence"]))
            .map(|e| c::field(e, "source_term"))
            .filter(|s| !s.is_empty())
            .collect::<HashSet<_>>();
        for e in required
            .iter_mut()
            .chain(session.iter_mut())
            .chain(advisory.iter_mut())
        {
            if terms.contains(&c::field(e, "s")) {
                e["conflict_fields"] = json!(["gender_or_grammar"]);
            }
        }
    }
    Ok(
        json!({"required":required,"session":session,"advisory":advisory,"entity_catalog":catalog,"authority_status":status,"authority":auth,"chapter_contexts":snapshots,"context_conflicts":conflicts}),
    )
}
fn prompt_entry(entry: &Value) -> Value {
    Value::Object(
        ["s", "t", "authority", "enforcement", "i", "conflict_fields"]
            .iter()
            .filter_map(|k| entry.get(*k).map(|v| ((*k).into(), v.clone())))
            .collect(),
    )
}
fn prompt_conflict(v: &Value) -> Value {
    let claims=c::list(&v["glossary_evidence"]).iter().filter(|i|i.is_object()).map(|i|json!({"s":c::field(i,"source_term"),"t":c::field(i,"target"),"claim":c::field(i,"glossary_value"),"authority":c::or_string(&i["authority"],"required")})).collect::<Vec<_>>();
    json!({"chapter":c::field(v,"chapter_path"),"entity":c::field(v,"entity_source_name"),"field":c::field(v,"field"),"chapter_context_claim":c::field(v,"context_value"),"chapter_context_text":c::field(v,"context_text"),"glossary_claims":claims,"status":"UNRESOLVED"})
}
fn json_block(lines: &mut Vec<String>, value: &Value) -> Result<()> {
    let fence = "\x60\x60\x60";
    lines.push(format!("{fence}json"));
    lines.push(serde_json::to_string_pretty(value)?);
    lines.push(fence.into());
    Ok(())
}
const REQUIRED:&str="REQUIRED_BINDINGS are project-local lexical decisions. Obey each binding according to its enforcement class: strict = use the canonical lexical anchor (grammatical inflection is allowed; synonym/name substitution is not); lexical_family = preserve the same canonical lexical family, including natural Russian derivation such as noun↔adjective when meaning is unchanged; flexible = prefer the listed wording for consistency, but natural synonym/coreference variation is allowed and is not a hard per-occurrence contract.";
const EXCEPTION:&str=" Exception: a one-character CJK entity key is context-sensitive. Apply its canonical name only when that occurrence clearly denotes the named entity; do not force the entity reading when the same glyph is used as a common lexical morpheme or inside a compound phrase.";
const SESSION:&str="SESSION_BINDINGS are canonical only for this translation session. They were reduced from the same source-grounded semantic preflight that built chapter memory. Use them consistently across parallel chapters; permanent REQUIRED_BINDINGS override them if a conflict exists.";
const ADVISORY:&str="ADVISORY_BINDINGS come from other enabled projects. Use them only when the current source context clearly has the same meaning; they never override the source or project-local bindings.";
const CONFLICT:&str="The application detected conflicting entity metadata. Do NOT guess a permanent canonical resolution and do NOT rewrite the glossary. For the cited chapter, SOURCE text is authoritative for local identity/grammar evidence. Keep glossary target spellings as lexical bindings, but do not propagate a conflicted gender/identity note as a fact. If the source itself is ambiguous, preserve that ambiguity.";
const CHAPTER:&str="This context is read-only disambiguation support. SOURCE_ATOMS/source HTML remains authoritative. Never add a fact merely because it appears here, and never expose a reveal earlier than the source does. If predecessor.translation_tail is present, use it only as a bounded Russian style/wording continuity reference; it must not override source facts or canonical glossary bindings.";

/// JSON field ordering can differ from Python; the semantic payload and original
/// instruction sentences remain identical. No internal provenance sent to model.
pub fn format(compiled: &Value) -> Result<String> {
    let required = c::list(&compiled["required"]);
    let session = c::list(&compiled["session"]);
    let advisory = c::list(&compiled["advisory"]);
    let snapshots = c::list(&compiled["chapter_contexts"]);
    let conflicts = c::list(&compiled["context_conflicts"]);
    if required.is_empty() && session.is_empty() && advisory.is_empty() && snapshots.is_empty() {
        return Ok(String::new());
    }
    let mut lines = Vec::new();
    if !required.is_empty() || !session.is_empty() || !advisory.is_empty() {
        lines.push("### TRANSLATION CONTEXT AUTHORITY".into());
        lines.push(format!(
            "GLOSSARY_STATUS: {}",
            c::or_string(&compiled["authority_status"], "EMPTY_EXPECTED")
        ));
    }
    if !required.is_empty() {
        let exception = required.iter().any(|e| {
            let s = c::field(e, "s");
            entity(&c::field(e, "i"))
                && trim(&s).chars().count() == 1
                && s.chars().any(language_cjk)
        });
        lines.push(if exception {
            format!("{REQUIRED}{EXCEPTION}")
        } else {
            REQUIRED.into()
        });
        json_block(
            &mut lines,
            &json!({"REQUIRED_BINDINGS":required.iter().map(prompt_entry).collect::<Vec<_>>()}),
        )?;
    }
    for (items, instruction, key) in [
        (session, SESSION, "SESSION_BINDINGS"),
        (advisory, ADVISORY, "ADVISORY_BINDINGS"),
    ] {
        if !items.is_empty() {
            lines.push(instruction.into());
            let mut block = json!({});
            block[key] = json!(items.iter().map(prompt_entry).collect::<Vec<_>>());
            json_block(&mut lines, &block)?;
        }
    }
    if !conflicts.is_empty() {
        lines.push("### UNRESOLVED GLOSSARY / CHAPTER-CONTEXT CONFLICTS".into());
        lines.push(CONFLICT.into());
        json_block(
            &mut lines,
            &json!({"CONFLICTS":conflicts.iter().map(prompt_conflict).collect::<Vec<_>>()}),
        )?;
    }
    let model = snapshots
        .iter()
        .filter_map(c::model_facing)
        .collect::<Vec<_>>();
    if !model.is_empty() {
        if !lines.is_empty() {
            lines.push(String::new());
        }
        lines.push("### SOURCE-DERIVED CHAPTER CONTEXT".into());
        lines.push(CHAPTER.into());
        json_block(&mut lines, &json!({"CHAPTER_CONTEXTS":model}))?;
    }
    Ok(lines.join("\n"))
}
