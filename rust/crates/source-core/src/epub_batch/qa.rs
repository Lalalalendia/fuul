//! Partial port of translation_gates: non-entity terminology and CJK evidence.
//! Receives project- and chapter-scoped compiled context, never a global glossary.
//! Entity substitutions and alias/coreference QA remain a separate required gate.
use crate::{
    chapter_context::{field, list},
    glossary_enforcement, source_snapshot,
    translation_unicode::casefold,
};
use serde_json::{json, Value};
use std::collections::HashMap;

mod forms;
mod lexical;
use lexical::{adjacent, binding_surface, core_tokens, family, short};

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
    .any(|marker| note.contains(marker))
}

fn finding(code: &str, severity: &str, blocking: bool, message: String, evidence: Value) -> Value {
    json!({"code":code,"severity":severity,"blocking":blocking,"message":message,"evidence":evidence})
}

// Python repr for ordinary lexical strings, including quote selection.
fn quote(text: &str) -> String {
    let delimiter = if text.contains('\'') && !text.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::new();
    out.push(delimiter);
    for c in text.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == delimiter => {
                out.push('\\');
                out.push(c);
            }
            _ => out.push(c),
        }
    }
    out.push(delimiter);
    out
}

fn strings(value: &Value) -> Vec<String> {
    list(value)
        .iter()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect()
}

fn slot_ids(slots: &[usize]) -> Vec<String> {
    slots
        .iter()
        .map(|index| format!("TGT_{index:06}"))
        .collect()
}

fn evidence(
    targets: &[String],
    slots: &[usize],
    target: &str,
    observed: &HashMap<usize, String>,
) -> Vec<Value> {
    let core = core_tokens(target);
    slots.iter().take(8).filter_map(|&index| {
        let text = targets.get(index)?;
        let words = forms::tokens(text);
        let surface = observed.get(&index).filter(|s| !s.is_empty()).cloned().unwrap_or_else(|| short(text, target));
        Some(json!({"target_slot_id":format!("TGT_{index:06}"),"target_length":text.chars().count(),
            "target_tokens_sample":words.into_iter().take(12).collect::<Vec<_>>(),
            "canonical_core_tokens":core,"observed_core_surface":(!surface.is_empty()).then_some(surface)}))
    }).collect()
}

struct Context<'a> {
    sources: &'a [String],
    targets: &'a [String],
    combined: &'a str,
    aligned: bool,
    exact: &'a Value,
}

impl Context<'_> {
    fn indexes(&self, original: &str) -> Vec<usize> {
        if !self.aligned {
            return Vec::new();
        }
        if self.exact.as_object().is_some_and(|m| !m.is_empty()) {
            let mut out = Vec::new();
            for index in list(&self.exact[original])
                .iter()
                .filter_map(Value::as_u64)
                .filter_map(|i| usize::try_from(i).ok())
            {
                if index < self.sources.len() && !out.contains(&index) {
                    out.push(index);
                }
            }
            return out;
        }
        self.sources
            .iter()
            .enumerate()
            .filter(|(_, s)| s.contains(original))
            .map(|(i, _)| i)
            .collect()
    }
}

struct Term {
    source: String,
    target: String,
    note: String,
    enforcement: &'static str,
}

impl Term {
    fn new(binding: &Value) -> Self {
        let source = field(binding, "s");
        let target = field(binding, "t");
        let note = field(binding, "i");
        let enforcement = glossary_enforcement::infer(
            &source,
            &note,
            &binding["provenance"],
            "",
            &field(binding, "enforcement"),
        );
        Self {
            source,
            target,
            note,
            enforcement,
        }
    }
    fn evidence(&self) -> Value {
        json!({"source":self.source,"target":self.target,"enforcement":self.enforcement})
    }
    fn found(&self, text: &str) -> bool {
        !binding_surface(text, &self.target, self.enforcement).is_empty()
    }
    fn relaxed(&self, ctx: &Context<'_>, index: usize) -> String {
        let text = &ctx.targets[index];
        let count = forms::tokens(&self.target).len();
        let observed = if count > 1 {
            short(text, &self.target)
        } else if count == 1 {
            family(text, &self.target)
        } else {
            String::new()
        };
        if !observed.is_empty() || index == 0 {
            observed
        } else {
            adjacent(&ctx.targets[index - 1], text, &self.target, &self.note)
        }
    }
}

fn non_entity(ctx: &Context<'_>, term: &Term, findings: &mut Vec<Value>) {
    if term.enforcement == "flexible" {
        return;
    }
    let indexes = ctx.indexes(&term.source);
    let mut missing = indexes
        .iter()
        .copied()
        .filter(|&i| !term.found(&ctx.targets[i]))
        .collect::<Vec<_>>();
    let established = term.found(ctx.combined);
    if established {
        let mut relaxed = Vec::new();
        let mut surfaces = HashMap::new();
        for &index in &missing {
            let value = term.relaxed(ctx, index);
            if !value.is_empty() {
                relaxed.push(index);
                surfaces.insert(index, value);
            }
        }
        if !relaxed.is_empty() {
            missing.retain(|i| !surfaces.contains_key(i));
            let mut data = term.evidence();
            data["target_slot_ids"] = json!(slot_ids(&relaxed));
            data["slot_evidence"] = json!(evidence(ctx.targets, &relaxed, &term.target, &surfaces));
            findings.push(finding("TERM_CANONICAL_SHORT_FORM", "info", false,
                format!("Для source term {} использована доказуемая литературная словоформа/анафора после того, как canonical anchor {} уже установлен в главе.", quote(&term.source), quote(&term.target)), data));
        }
    }
    let absent = if indexes.is_empty() {
        !established
    } else {
        !missing.is_empty()
    };
    if absent {
        let mut data = term.evidence();
        if !missing.is_empty() {
            data["target_slot_ids"] = json!(slot_ids(&missing));
            data["slot_evidence"] = json!(evidence(
                ctx.targets,
                &missing,
                &term.target,
                &HashMap::new()
            ));
        }
        let blocking =
            !missing.is_empty() && matches!(term.enforcement, "strict" | "lexical_family");
        findings.push(finding(
            "TERM_REQUIRED_MISSING",
            "high",
            blocking,
            format!(
                "Для source term {} не найден canonical lexical anchor {}.",
                quote(&term.source),
                quote(&term.target)
            ),
            data,
        ));
    }
}

fn residue(target: &Value) -> Option<Value> {
    let chars = strings(&target["cjk_residue"]);
    (!chars.is_empty()).then(|| finding("CJK_RESIDUE", "high", false,
        format!("В русском visible text остались CJK-символы: {}.", quote(&chars.iter().take(12).cloned().collect::<Vec<_>>().join(""))),
        json!({"sample":chars.iter().take(24).cloned().collect::<Vec<_>>().join(""),"count":chars.len()})))
}

/// Return evaluated non-entity findings and explicitly list entity terms
/// still requiring the original entity-specific gate. Never accept a chapter
/// on this partial report. exact is a term -> slot indexes map supplied by the
/// original-equivalent matcher; an empty map preserves the substring fallback.
pub fn lexical_gates(
    source: &str,
    target: &str,
    compiled: &Value,
    exact: &Value,
    alignment: Option<bool>,
) -> Value {
    let prepared = source_snapshot::prepare_source(source, "", "", None);
    let target = source_snapshot::prepare_target(target);
    let sources = strings(&prepared["visible_text_nodes"]);
    let targets = strings(&target["visible_text_nodes"]);
    let combined = field(&target, "combined_text");
    let ctx = Context {
        sources: &sources,
        targets: &targets,
        combined: &combined,
        aligned: !sources.is_empty() && sources.len() == targets.len() && alignment != Some(false),
        exact,
    };
    let required = list(&compiled["required"]);
    let mut findings = Vec::new();
    let mut pending = Vec::new();
    if alignment == Some(false) && !required.is_empty() {
        findings.push(finding("ALIGNMENT_UNPROVEN_TERM_QA","warning",false,
            "Позиционный terminology QA не блокирует перевод: source→target alignment не доказан machine-owned coverage contract.".into(),
            json!({"required_terms":required.len()})));
    }
    for binding in required {
        let term = Term::new(binding);
        if term.target.contains(['/', '|']) {
            findings.push(finding(
                "TERM_AMBIGUOUS_CANON",
                "warning",
                false,
                format!(
                    "Нельзя строго проверить неоднозначный canonical target для {}: {}.",
                    quote(&term.source),
                    quote(&term.target)
                ),
                term.evidence(),
            ));
        } else if entity(&term.note) {
            pending.push(term.source);
        } else {
            non_entity(&ctx, &term, &mut findings);
        }
    }
    findings.extend(residue(&target));
    json!({"findings":findings,"pending_entity_terms":pending})
}

/// Local advisory only, even when high severity. Python does not mark
/// CJK_RESIDUE as blocking. No claim that glossary QA ran without context.
pub(super) fn cjk_only(html: &str) -> Value {
    json!(residue(&source_snapshot::prepare_target(html))
        .into_iter()
        .collect::<Vec<_>>())
}

pub fn lexical_probe(operation: &str, text: &str, target: &str, plural: bool) -> Value {
    match operation {
        "inflections" => json!(forms::inflections(target, plural)),
        "family_bases" => json!(forms::family_bases(target)),
        "canonical" => json!(lexical::canonical(text, target, plural)),
        "core_tokens" => json!(core_tokens(target)),
        "short" => json!(short(text, target)),
        "family" => json!(family(text, target)),
        _ => Value::Null,
    }
}
