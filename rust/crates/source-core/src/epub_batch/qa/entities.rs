//! Frozen Python entity-specific terminology gates, independent of publication.
use super::{
    diagnostics::{finding, quote, slot_ids},
    forms::tokens,
    lexical::canonical,
};
use crate::{
    book_text::trim,
    chapter_context::field,
    translation_unicode::{casefold, nfkc},
};
use serde_json::{json, Value};
use std::cmp::Reverse;

pub(super) fn is_entity(note: &str) -> bool {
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

fn cjk(c: char) -> bool {
    matches!(
        c,
        '\u{3400}'..='\u{4dbf}'
            | '\u{4e00}'..='\u{9fff}'
            | '\u{f900}'..='\u{faff}'
            | '\u{3040}'..='\u{30ff}'
            | '\u{ac00}'..='\u{d7af}'
            | '\u{20000}'..='\u{2ee5f}'
            | '\u{2f800}'..='\u{2fa1f}'
            | '\u{30000}'..='\u{323af}'
    )
}

fn ambiguous(source: &str, original: &str) -> bool {
    let original = nfkc(trim(original));
    let mut chars = original.chars();
    let Some(name) = chars.next() else {
        return false;
    };
    if chars.next().is_some() || !cjk(name) {
        return false;
    }
    let source = nfkc(source);
    let chars = source.chars().collect::<Vec<_>>();
    let mut found = false;
    for (index, &c) in chars.iter().enumerate() {
        if c != name {
            continue;
        }
        found = true;
        let left = index.checked_sub(1).is_some_and(|i| cjk(chars[i]));
        let right = chars.get(index + 1).is_some_and(|&c| cjk(c));
        if !left && !right {
            return false;
        }
    }
    found
}

fn unambiguous(source: &str, binding: &Value) -> bool {
    let original = field(binding, "s");
    !original.is_empty() && source.contains(&original) && !ambiguous(source, &original)
}

fn russian_name(token: &str) -> bool {
    let mut chars = token.chars();
    chars.next().is_some_and(|c| matches!(c, 'А'..='Я' | 'Ё'))
        && chars.all(|c| matches!(c, 'А'..='Я' | 'а'..='я' | 'Ё' | 'ё' | '-'))
}

fn alias_surface(text: &str, target: &str, note: &str) -> String {
    let target_folded = casefold(trim(target));
    for part in note.split(';') {
        let candidate = trim(part);
        let folded = casefold(candidate);
        if candidate.is_empty() || folded.starts_with("type=") || folded == target_folded {
            continue;
        }
        let words = tokens(candidate);
        if !(1..=4).contains(&words.len()) || !words.iter().all(|word| russian_name(word)) {
            continue;
        }
        let observed = canonical(text, candidate, false);
        if !observed.is_empty() {
            return observed;
        }
    }
    String::new()
}

fn substitution<'a>(
    source: &str,
    target: &str,
    expected: &Value,
    catalog: &'a [Value],
) -> Option<&'a Value> {
    let mut source_entities = catalog.iter().filter(|row| unambiguous(source, row));
    let only = source_entities.next()?;
    if only["s"] != expected["s"] || source_entities.next().is_some() {
        return None;
    }
    let mut candidates = catalog
        .iter()
        .filter(|row| row["s"] != expected["s"])
        .collect::<Vec<_>>();
    // Python sorting is stable for equal canonical-name lengths.
    candidates.sort_by_cached_key(|row| Reverse(field(row, "t").chars().count()));
    candidates.into_iter().find(|row| {
        let name = field(row, "t");
        !name.is_empty() && !canonical(target, &name, false).is_empty()
    })
}

pub(super) struct Scope<'a> {
    pub sources: &'a [String],
    pub targets: &'a [String],
    pub combined: &'a str,
    pub indexes: &'a [usize],
    pub catalog: &'a [Value],
}

#[derive(Default)]
struct Observations {
    substitutions: Vec<(usize, Value)>,
    aliases: Vec<(usize, String)>,
    missing: Vec<usize>,
    ambiguous: Vec<usize>,
}

fn inspect(scope: &Scope<'_>, binding: &Value) -> Observations {
    let original = field(binding, "s");
    let target = field(binding, "t");
    let note = field(binding, "i");
    let mut out = Observations::default();
    for &index in scope.indexes {
        let source = &scope.sources[index];
        let text = &scope.targets[index];
        if ambiguous(source, &original) {
            out.ambiguous.push(index);
        } else if !canonical(text, &target, false).is_empty() {
            continue;
        } else if let Some(replacement) = substitution(source, text, binding, scope.catalog) {
            out.substitutions.push((
                index,
                json!({"source":replacement["s"],"target":replacement["t"]}),
            ));
        } else {
            let alias = alias_surface(text, &target, &note);
            if alias.is_empty() {
                out.missing.push(index);
            } else {
                out.aliases.push((index, alias));
            }
        }
    }
    out
}

fn indexed<T>(rows: &[(usize, T)]) -> Vec<String> {
    slot_ids(&rows.iter().map(|(index, _)| *index).collect::<Vec<_>>())
}

fn substitution_finding(obs: &Observations, base: &Value) -> Option<Value> {
    if obs.substitutions.is_empty() {
        return None;
    }
    let mut evidence = base.clone();
    evidence["target_slot_ids"] = json!(indexed(&obs.substitutions));
    evidence["substitutions"] = json!(obs
        .substitutions
        .iter()
        .map(|(_, row)| row)
        .collect::<Vec<_>>());
    Some(finding(
        "TERM_ENTITY_SUBSTITUTION",
        "high",
        true,
        format!(
            "Вместо entity {} → {} найден canonical target другого персонажа.",
            quote(&field(base, "source")),
            quote(&field(base, "target"))
        ),
        evidence,
    ))
}

fn alias_finding(obs: &Observations, base: &Value) -> Option<Value> {
    if obs.aliases.is_empty() {
        return None;
    }
    let mut evidence = base.clone();
    evidence["target_slot_ids"] = json!(indexed(&obs.aliases));
    evidence["observed_aliases"] =
        json!(obs.aliases.iter().map(|(_, name)| name).collect::<Vec<_>>());
    Some(finding(
        "TERM_ENTITY_ALIAS_DRIFT",
        "high",
        true,
        format!(
            "Для entity {} использовано явное альтернативное имя вместо canonical {}.",
            quote(&field(base, "source")),
            quote(&field(base, "target"))
        ),
        evidence,
    ))
}

fn unverified_finding(obs: &Observations, established: bool, base: &Value) -> Option<Value> {
    if (obs.missing.is_empty() || established) && obs.ambiguous.is_empty() {
        return None;
    }
    let original = quote(&field(base, "source"));
    let target = quote(&field(base, "target"));
    let mut evidence = base.clone();
    evidence["target_slot_ids"] = json!(slot_ids(&obs.missing));
    let message = if obs.ambiguous.is_empty() {
        format!("Для entity {original} не найдено имя {target}; возможна корректная местоименная/coreference замена.")
    } else {
        evidence["reason"] = json!("short_cjk_entity_ambiguous_context");
        evidence["ambiguous_target_slot_ids"] = json!(slot_ids(&obs.ambiguous));
        format!("Односимвольная CJK entity {original} → {target} встретилась в лексически неоднозначном контексте; строгая подмена персонажа не доказана.")
    };
    Some(finding(
        "TERM_ENTITY_UNVERIFIED",
        "warning",
        false,
        message,
        evidence,
    ))
}

pub(super) fn evaluate(scope: &Scope<'_>, binding: &Value, evidence: Value) -> Vec<Value> {
    let obs = inspect(scope, binding);
    let established = !canonical(scope.combined, &field(binding, "t"), false).is_empty();
    [
        substitution_finding(&obs, &evidence),
        alias_finding(&obs, &evidence),
        unverified_finding(&obs, established, &evidence),
    ]
    .into_iter()
    .flatten()
    .collect()
}
