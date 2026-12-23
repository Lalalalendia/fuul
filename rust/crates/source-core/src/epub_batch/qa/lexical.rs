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

/// Reuse the existing bounded Russian inflections for all non-overlapping
/// occurrences in an aligned fragment. This is lexical evidence, not a
/// semantic or grammatical verdict.
pub struct CanonicalMatcher {
    expected: Vec<std::collections::BTreeSet<String>>,
}

impl CanonicalMatcher {
    pub fn new(target: &str) -> Self {
        Self {
            expected: tokens(target)
                .iter()
                .map(|token| inflections(token, true))
                .collect(),
        }
    }

    pub fn surfaces(&self, text: &str) -> Vec<String> {
        let actual = tokens(text);
        let width = self.expected.len();
        if width == 0 || actual.len() < width {
            return Vec::new();
        }
        let normalized = actual
            .iter()
            .map(|word| normalize(word))
            .collect::<Vec<_>>();
        let mut found = Vec::new();
        let mut i = 0;
        while i + width <= actual.len() {
            if normalized[i..i + width]
                .iter()
                .zip(&self.expected)
                .all(|(word, forms)| forms.contains(word))
            {
                found.push(actual[i..i + width].join(" "));
                i += width;
            } else {
                i += 1;
            }
        }
        found
    }
}

#[cfg(test)]
mod consistency_tests {
    use super::CanonicalMatcher;

    #[test]
    fn counts_inflections_without_overlapping_or_substring_matches() {
        let matcher = CanonicalMatcher::new("Древо Мира");
        assert_eq!(
            matcher.surfaces("У Древа Мира стояло Древо Мира."),
            vec!["Древа Мира", "Древо Мира"]
        );
        assert!(matcher.surfaces("поддрево Мира").is_empty());
    }
}
