//! Ordered morphology and sliding-window fuzzy cascade at the fixed 94 profile.
use super::similarity::token_set_ratio;
use crate::{
    glossary_matcher::Matcher,
    translation_unicode::{is_word, nfkc},
};
use std::collections::{HashMap, HashSet};

fn words(text: &str) -> Vec<String> {
    let clean: String = text
        .to_lowercase()
        .chars()
        .map(|c| if is_word(c) { c } else { ' ' })
        .collect();
    clean.split_whitespace().map(str::to_owned).collect()
}

fn stem(word: &str) -> &str {
    ["'s", "es", "s"]
        .into_iter()
        .find_map(|suffix| word.strip_suffix(suffix))
        .unwrap_or(word)
}

fn ordered_term(term: &str) -> String {
    words(&nfkc(term))
        .iter()
        .filter(|w| {
            !matches!(
                w.as_str(),
                "the" | "a" | "an" | "to" | "in" | "on" | "of" | "for" | "with" | "am" | "i"
            )
        })
        .map(|w| stem(w))
        .filter(|w| !w.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

fn ordered(keys: &[String], text: &[String], found: &mut HashSet<String>) {
    let mut map: HashMap<String, Vec<&String>> = HashMap::new();
    for key in keys {
        let term = ordered_term(key);
        if !term.is_empty() {
            map.entry(term).or_default().push(key);
        }
    }
    let matcher = Matcher::new(map.keys().cloned());
    for term in matcher.exact(&[text.join(" ")]) {
        if let Some(keys) = map.get(&term) {
            found.extend(keys.iter().map(|key| (*key).clone()));
        }
    }
}

fn bigram(word: &str) -> Option<String> {
    let mut chars = word.chars();
    Some([chars.next()?, chars.next()?].into_iter().collect())
}

fn counts(text: &str) -> HashMap<char, usize> {
    let mut out = HashMap::new();
    for c in text.chars() {
        *out.entry(c).or_insert(0) += 1;
    }
    out
}

struct Term {
    words: Vec<String>,
    clean: String,
    len: usize,
    counts: HashMap<char, usize>,
}

impl Term {
    fn new(key: &str) -> Self {
        let words = words(&nfkc(key));
        let clean = words.join(" ");
        let joined = words.concat();
        Self {
            words,
            clean,
            len: joined.chars().count(),
            counts: counts(&joined),
        }
    }

    fn gate(&self, window: &[String]) -> Option<f64> {
        let joined = window.concat();
        let size = joined.chars().count() as f64;
        let length = self.len as f64;
        let ratio = 0.94;
        let leeway = 1.0 - ratio;
        if size < length * (ratio - leeway * 0.5) || size > length * (1.0 + leeway * 0.5) * 1.2 {
            return None;
        }
        let actual = counts(&joined);
        let shared = self
            .counts
            .keys()
            .filter(|c| actual.contains_key(c))
            .count();
        if (shared as f64) / (self.counts.len() as f64) < ratio * 0.75 {
            return None;
        }
        let common: usize = self
            .counts
            .iter()
            .map(|(c, n)| (*n).min(*actual.get(c).unwrap_or(&0)))
            .sum();
        let coverage = common as f64 / length;
        (coverage >= ratio * 0.6).then_some(coverage)
    }

    fn matches_window(&self, text: &[String], start: usize, anchor: usize) -> bool {
        let Some(window) = text.get(start..start.saturating_add(self.words.len())) else {
            return false;
        };
        let Some(coverage) = self.gate(window) else {
            return false;
        };
        if coverage >= 0.9 * 0.94_f64.powi(2) {
            return true;
        }
        let expanded_start = anchor.saturating_sub(2);
        let expanded_end = anchor
            .saturating_add(self.words.len())
            .saturating_add(2)
            .min(text.len());
        token_set_ratio(&self.clean, &text[expanded_start..expanded_end].join(" ")) + 5.0 >= 94.0
    }

    fn matches(&self, text: &[String], index: &HashMap<String, Vec<usize>>) -> bool {
        if self.len == 0 {
            return false;
        }
        let mut anchors = self
            .words
            .iter()
            .filter_map(|word| bigram(word))
            .filter_map(|prefix| index.get(&prefix))
            .flatten()
            .copied()
            .collect::<Vec<_>>();
        anchors.sort_unstable();
        anchors.dedup();
        let mut checked = HashSet::new();
        for anchor in anchors {
            for start in anchor.saturating_sub(2)..=anchor {
                if checked.insert(start) && self.matches_window(text, start, anchor) {
                    return true;
                }
            }
        }
        false
    }
}

pub(super) fn expand(keys: &[String], text: &str, found: &mut HashSet<String>) {
    let text = words(text);
    ordered(keys, &text, found);
    let mut index: HashMap<String, Vec<usize>> = HashMap::new();
    for (i, word) in text.iter().enumerate() {
        if let Some(prefix) = bigram(word) {
            index.entry(prefix).or_default().push(i);
        }
    }
    for key in keys {
        if !found.contains(key) && Term::new(key).matches(&text, &index) {
            found.insert(key.clone());
        }
    }
}
