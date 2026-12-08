//! Existing glossary authority classes and semantic promotion gates.
use crate::{book_text::trim, translation_unicode::casefold};
use regex::Regex;
use serde_json::Value;
use std::sync::OnceLock;
const STRICT_NOTES: &[&str] = &[
    "персонаж",
    "псевдоним",
    "личный титул",
    "организация",
    "локация",
    "город",
    "страна",
    "регион",
    "континент",
    "божество",
    "клан",
    "фракция",
    "орден",
];
const MATERIAL_NOTES: &[&str] = &[
    "металл",
    "сплав",
    "материал",
    "руда",
    "артефакт",
    "уникальное оружие",
    "особое оружие",
];
pub fn normalize(s: &str) -> &'static str {
    match casefold(trim(s)).as_str() {
        "strict" | "hard" | "exact" | "required" => "strict",
        "lexical_family" | "family" | "morphological" | "morphology" => "lexical_family",
        "flexible" | "soft" | "preferred" => "flexible",
        _ => "",
    }
}
pub fn note_kind(note: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)(?:^|[;\s])type\s*=\s*([a-z_]+)").unwrap())
        .captures(note)
        .and_then(|c| c.get(1))
        .map(|m| casefold(m.as_str()))
        .unwrap_or_default()
}
fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn first<'a>(a: &[&'a str]) -> &'a str {
    a.iter().copied().find(|v| !v.is_empty()).unwrap_or("")
}
pub fn infer(
    original: &str,
    note: &str,
    provenance: &Value,
    kind: &str,
    explicit: &str,
) -> &'static str {
    let e = normalize(explicit);
    if !e.is_empty() {
        return e;
    }
    let e = normalize(first(&[
        s(provenance, "enforcement"),
        s(provenance, "enforcement_class"),
    ]));
    if !e.is_empty() {
        return e;
    }
    let note = casefold(trim(note));
    let from_note = note_kind(&note);
    let kind = casefold(trim(first(&[
        kind,
        s(provenance, "semantic_kind"),
        &from_note,
    ])));
    if matches!(
        kind.as_str(),
        "person" | "alias" | "place" | "organization" | "event" | "title"
    ) {
        return "strict";
    }
    if matches!(kind.as_str(), "technique" | "item" | "rank") {
        return "lexical_family";
    }
    if STRICT_NOTES.iter().any(|m| note.contains(m)) {
        return "strict";
    }
    if MATERIAL_NOTES.iter().any(|m| note.contains(m)) {
        return "lexical_family";
    }
    if trim(original).ends_with(['族', '會', '会', '盟', '派', '門', '门', '教', '團', '团'])
    {
        return "strict";
    }
    let semantic = casefold(s(provenance, "source")).contains("semantic_preflight")
        || casefold(s(provenance, "promoted_from")) == "session_canonical"
        || provenance
            .get("semantic_kind")
            .is_some_and(|v| !v.is_null());
    if semantic || matches!(kind.as_str(), "concept" | "other") {
        "flexible"
    } else {
        "strict"
    }
}
pub fn promotion(binding: &Value, evidence_count: i64, confidence: f64) -> (bool, &'static str) {
    let source = trim(first(&[s(binding, "original"), s(binding, "source")]));
    let note = trim(s(binding, "note"));
    let provenance = &binding["provenance"];
    let note_type = note_kind(note);
    let e = infer(
        source,
        note,
        provenance,
        first(&[s(provenance, "semantic_kind"), &note_type]),
        s(binding, "enforcement"),
    );
    let count = evidence_count.max(0);
    let conf = confidence.max(0.0).min(1.0);
    let eligible = match e {
        "strict" => count >= 1 && conf >= 0.65,
        "lexical_family" => {
            if MATERIAL_NOTES.iter().any(|m| casefold(note).contains(m)) {
                count >= 1 && conf >= 0.65
            } else {
                count >= 2 || conf >= 0.90
            }
        }
        _ => count >= 2 && conf >= 0.75,
    };
    (eligible, e)
}
