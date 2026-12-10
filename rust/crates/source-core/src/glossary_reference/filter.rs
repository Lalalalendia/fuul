//! Original candidate search and embedded terms, then language-specific expansion.
use super::alphabet;
use crate::{
    glossary_matcher::{candidate_matches, language_cjk},
    translation_unicode::nfkc,
};
use std::collections::HashSet;

pub(super) fn select(keys: &[String], text: &str) -> HashSet<String> {
    if keys.is_empty() || text.is_empty() {
        return HashSet::new();
    }
    let mut found = candidate_matches(keys, text);
    if !found.is_empty() {
        let wall = found
            .iter()
            .map(String::as_str)
            .collect::<Vec<_>>()
            .join("\0");
        for key in keys {
            if wall.contains(key) {
                found.insert(key.clone());
            }
        }
    }
    // At 94 with segmentation disabled the original CJK path only keeps
    // candidate anchors; it neither validates with Jieba nor expands relatives.
    let normalized = nfkc(text);
    if !normalized.chars().any(language_cjk) {
        alphabet::expand(keys, &normalized, &mut found);
    }
    found
}
