//! Original semantic audit payload and exact evidence validation; no provider I/O.
use crate::{
    book_text::{trim, Result},
    chapter_context::{list, sha},
};
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::HashMap, sync::OnceLock};

mod payload;
mod policy;
pub use payload::{build_payload, build_payload_from_units};

const INSTRUCTION: &str = r#"You are a bilingual Chinese-to-Russian semantic fidelity auditor.
Compare SOURCE_UNITS with their explicitly paired TARGET_SLOTS. Report only meaning-transfer problems. Do not rewrite the translation.
Ignore style preferences, terminology choice, HTML, punctuation, numeric formatting, and residual CJK. Different numeric notation or word order is not itself an error; report a numeric/date difference only when it changes the source meaning, using category MEANING.
Allowed categories: OMISSION, ADDITION, NEGATION, ROLE_SWAP, CAUSALITY, RELATION, REFERENCE, MEANING.
CANON_AUTHORITY is the ONLY cross-chapter glossary/canon authority available to you. Never use outside knowledge, another edition, prior book knowledge, or assumptions about a named character. In particular, do not assert a character gender/identity/canonical role unless it is explicit in the cited SOURCE_UNITS or in a matching REQUIRED binding. If CANON_AUTHORITY says NO_CANONICAL_BINDINGS, absence of canon is uncertainty, not permission to invent one.
For each finding, set evidence_basis to exactly one of SOURCE_EXPLICIT, GLOSSARY_BINDING, BOOK_CONFIRMED, INFERENCE, EXTERNAL_KNOWLEDGE. SOURCE_EXPLICIT means the cited source unit itself proves the claim. GLOSSARY_BINDING and BOOK_CONFIRMED require a matching supplied authority entry. INFERENCE and EXTERNAL_KNOWLEDGE are review-only and must always use uncertain=true. Never hide an inference behind SOURCE_EXPLICIT.
Every finding must cite exactly one provided source_unit_id and one paired target_slot_id. If SOURCE_UNITS contains target_slot_ids, choose target_slot_id only from that list. source_excerpt must be an exact substring of that source unit. translation_excerpt must be an exact substring of the cited target slot; for a true omission it may be empty.
If evidence is ambiguous or context is insufficient, set uncertain=true and explain the uncertainty. Never convert uncertainty into a fact.
Severity: medium = local semantic risk; high = materially changes proposition/agency/relation; critical = reverses or destroys a central proposition.
Return strict JSON only, exactly: {"findings":[{"source_unit_id":"...","target_slot_id":"TGT_000000","category":"NEGATION","severity":"high","confidence":0.98,"uncertain":false,"evidence_basis":"SOURCE_EXPLICIT","source_excerpt":"...","translation_excerpt":"...","message":"Краткое объяснение на русском"}]}

"#;

pub fn build_prompt(payload: &Value) -> Result<String> {
    Ok(format!(
        "{INSTRUCTION}CANON_AUTHORITY:\n{}\n\nSOURCE_UNITS:\n{}\n\nTARGET_SLOTS:\n{}",
        serde_json::to_string_pretty(&payload["authority"])?,
        serde_json::to_string_pretty(&payload["source_units"])?,
        serde_json::to_string_pretty(&payload["target_slots"])?
    ))
}

pub fn finding_key(unit: &str, slot: &str, code: &str, source: &str, target: &str) -> String {
    let hash = sha(&[unit, slot, code, source, target].join("\0"));
    format!("SF_{}", &hash[..20])
}

pub(super) fn clean(raw: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let text = trim(raw);
    if text.starts_with("```") {
        let re = RE.get_or_init(|| Regex::new(r"(?i)^\s*```(?:json)?\s*|\s*```\s*$").unwrap());
        trim(&re.replace_all(text, "")).to_owned()
    } else {
        text.to_owned()
    }
}

fn confidence(raw: &Value) -> Option<f64> {
    let number = match raw.get("confidence") {
        None => 0.0,
        Some(Value::Bool(b)) => {
            if *b {
                1.0
            } else {
                0.0
            }
        }
        Some(Value::String(s)) => trim(s).parse().ok()?,
        Some(value) => value.as_f64()?,
    };
    (0.0..=1.0).contains(&number).then_some(number)
}

struct Claim<'a> {
    unit: &'a str,
    slot: &'a str,
    category: String,
    severity: String,
    source: &'a str,
    target: &'a str,
    message: &'a str,
    confidence: f64,
    fragment: Option<&'a Value>,
}

struct Scope<'a> {
    sources: HashMap<&'a str, &'a Value>,
    targets: HashMap<&'a str, &'a str>,
}

fn classification(raw: &Value) -> Option<(String, String)> {
    let category = raw["category"].as_str()?.to_uppercase();
    let severity = raw["severity"].as_str()?.to_lowercase();
    if !matches!(
        category.as_str(),
        "OMISSION"
            | "ADDITION"
            | "NEGATION"
            | "ROLE_SWAP"
            | "CAUSALITY"
            | "RELATION"
            | "REFERENCE"
            | "MEANING"
    ) || !matches!(severity.as_str(), "medium" | "high" | "critical")
    {
        return None;
    }
    Some((category, severity))
}

fn paired_slot<'a>(raw: &'a Value, source_unit: &'a Value) -> Option<(&'a str, Option<&'a Value>)> {
    let allowed = list(&source_unit["target_slot_ids"]);
    let fallback = [source_unit["target_slot_id"].clone()];
    let allowed = if allowed.is_empty() {
        &fallback[..]
    } else {
        allowed
    };
    let slot = if raw["target_slot_id"].is_null() && allowed.len() == 1 {
        source_unit["target_slot_ids"]
            .as_array()
            .and_then(|a| a.first())
            .and_then(Value::as_str)
            .or_else(|| source_unit["target_slot_id"].as_str())?
    } else {
        raw["target_slot_id"].as_str()?
    };
    let index = allowed.iter().position(|v| v.as_str() == Some(slot))?;
    let fragments = list(&source_unit["target_fragment_ids"]);
    let fragment = (fragments.len() == allowed.len()).then(|| &fragments[index]);
    Some((slot, fragment))
}

impl<'a> Scope<'a> {
    fn new(payload: &'a Value) -> Self {
        Self {
            sources: list(&payload["source_units"])
                .iter()
                .filter_map(|u| Some((u["source_unit_id"].as_str()?, u)))
                .collect(),
            targets: list(&payload["target_slots"])
                .iter()
                .filter_map(|u| Some((u["target_slot_id"].as_str()?, u["text"].as_str()?)))
                .collect(),
        }
    }
    fn claim(&self, raw: &'a Value) -> Option<Claim<'a>> {
        let unit = raw["source_unit_id"].as_str()?;
        let source_unit = self.sources.get(unit)?;
        let (category, severity) = classification(raw)?;
        let (slot, fragment) = paired_slot(raw, source_unit)?;
        let source = raw["source_excerpt"].as_str()?;
        let target = raw
            .get("translation_excerpt")
            .map_or(Some(""), Value::as_str)?;
        let message = trim(raw["message"].as_str()?);
        if source.is_empty()
            || !source_unit["source_text"].as_str()?.contains(source)
            || message.is_empty()
        {
            return None;
        }
        if !self.targets.get(slot)?.contains(target)
            || (target.is_empty() && category != "OMISSION")
        {
            return None;
        }
        Some(Claim {
            unit,
            slot,
            category,
            severity,
            source,
            target,
            message,
            confidence: confidence(raw)?,
            fragment,
        })
    }
}

impl Claim<'_> {
    fn finding(&self, raw: &Value, authority: &Value) -> Value {
        let basis = raw
            .get("evidence_basis")
            .map_or(Some("SOURCE_EXPLICIT"), Value::as_str)
            .unwrap_or("")
            .to_uppercase();
        let p = policy::evaluate(
            &basis,
            self.message,
            self.source,
            self.confidence,
            raw["uncertain"] == true,
            authority,
        );
        let code = format!("SEMANTIC_{}", self.category);
        let key = finding_key(self.unit, self.slot, &code, self.source, self.target);
        let severity = if p["uncertain"] == true {
            "warning"
        } else {
            &self.severity
        };
        json!({"finding_key":key,"code":code,"severity":severity,"message":self.message,
            "source_unit_id":self.unit,"evidence_basis":p["effective_evidence_basis"],"repair_allowed":p["repair_allowed"],
            "evidence":{"finding_key":key,"category":self.category,"model_severity":self.severity,
            "confidence":self.confidence,"uncertain":p["uncertain"],"repair_allowed":p["repair_allowed"],
            "model_evidence_basis":p["model_evidence_basis"],"effective_evidence_basis":p["effective_evidence_basis"],
            "demotion_reasons":p["demotion_reasons"],"authority_matches":p["authority_matches"],"book_matches":p["book_matches"],
            "source_excerpt":self.source,"translation_excerpt":self.target,"target_slot_id":self.slot,"target_fragment_id":self.fragment}})
    }
}

pub fn parse_response(raw: &str, payload: &Value) -> Result<Value> {
    let parsed: Value = serde_json::from_str(&clean(raw))?;
    let rows = parsed["findings"]
        .as_array()
        .ok_or("Semantic audit должен вернуть JSON object с массивом findings.")?;
    let scope = Scope::new(payload);
    let findings = rows
        .iter()
        .filter_map(|row| {
            scope
                .claim(row)
                .map(|claim| claim.finding(row, &payload["authority"]))
        })
        .collect::<Vec<_>>();
    Ok(
        json!({"completed":true,"invalid_findings":rows.len()-findings.len(),"findings":findings,"error":null}),
    )
}

/// Provider/JSON failure is explicitly uncertain, never an empty successful audit.
pub fn unavailable(error_type: &str, error: &str) -> Value {
    json!({"completed":false,"invalid_findings":0,"error":error,"findings":[{
        "code":"SEMANTIC_AUDIT_UNAVAILABLE","severity":"warning","message":format!("Семантический аудит не завершен: {error_type}: {error}"),
        "source_unit_id":null,"repair_allowed":false,"evidence":{"error_type":error_type,"error":error,
        "uncertain":true,"repair_allowed":false,"effective_evidence_basis":"INFERENCE"}}]})
}
