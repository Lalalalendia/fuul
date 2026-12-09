//! Original morphology-aware target surfaces and adjacent coreference.
use super::forms::{family_bases, inflections, normalize, tokens};
use crate::translation_unicode::casefold;

pub(super) fn canonical(text: &str, target: &str, plural: bool) -> String {
    let expected = tokens(target)
        .iter()
        .map(|token| inflections(token, plural))
        .collect::<Vec<_>>();
    let actual = tokens(text);
    if expected.is_empty() || actual.len() < expected.len() {
        return String::new();
    }
    for window in actual.windows(expected.len()) {
        if window
            .iter()
            .zip(&expected)
            .all(|(token, forms)| forms.contains(&normalize(token)))
        {
            return window.join(" ");
        }
    }
    String::new()
}

pub(super) fn core_tokens(target: &str) -> Vec<String> {
    let words = tokens(target)
        .into_iter()
        .map(normalize)
        .collect::<Vec<_>>();
    if words.len() <= 1 {
        return words;
    }
    let longest = words.iter().map(|s| s.chars().count()).max().unwrap_or(0);
    let mut core = words
        .iter()
        .filter(|s| {
            let n = s.chars().count();
            n >= 5 && n >= longest.saturating_sub(2)
        })
        .cloned()
        .collect::<Vec<_>>();
    if core.is_empty() {
        if let Some(word) = words.iter().find(|s| s.chars().count() == longest) {
            core.push(word.clone());
        }
    }
    core
}

pub(super) fn short(text: &str, target: &str) -> String {
    let forms = core_tokens(target)
        .iter()
        .flat_map(|word| inflections(word, true))
        .collect::<std::collections::BTreeSet<_>>();
    tokens(text)
        .into_iter()
        .find(|token| forms.contains(&normalize(token)))
        .unwrap_or("")
        .into()
}

pub(super) fn family(text: &str, target: &str) -> String {
    let words = tokens(target);
    let [word] = words.as_slice() else {
        return String::new();
    };
    let forms = family_bases(word)
        .iter()
        .flat_map(|base| inflections(base, true))
        .collect::<std::collections::BTreeSet<_>>();
    tokens(text)
        .into_iter()
        .find(|token| forms.contains(&normalize(token)))
        .unwrap_or("")
        .into()
}

pub(super) fn binding_surface(text: &str, target: &str, enforcement: &str) -> String {
    let found = canonical(text, target, true);
    if !found.is_empty() || enforcement != "lexical_family" {
        found
    } else {
        family(text, target)
    }
}

pub(super) fn adjacent(previous: &str, current: &str, target: &str, note: &str) -> String {
    if canonical(previous, target, true).is_empty() {
        return String::new();
    }
    let words = tokens(target);
    if words.len() > 1 {
        let forms = inflections(words[0], true);
        if let Some(word) = tokens(current)
            .into_iter()
            .find(|token| forms.contains(&normalize(token)))
        {
            return word.into();
        }
    }
    let note = casefold(note);
    if ["локация", "город", "страна", "регион", "континент"]
        .iter()
        .any(|marker| note.contains(marker))
    {
        if let Some(word) = tokens(current).into_iter().find(|token| {
            matches!(
                normalize(token).as_str(),
                "там" | "туда" | "оттуда" | "здесь" | "сюда" | "отсюда"
            )
        }) {
            return word.into();
        }
    }
    String::new()
}
