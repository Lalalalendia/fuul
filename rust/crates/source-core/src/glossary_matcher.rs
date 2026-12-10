//! Compiled exact matcher for immutable visible source nodes. A trie per
//! boundary group preserves longest-first, non-overlapping legacy semantics.
use crate::{
    book_text::trim,
    translation_unicode::{is_cjk, is_word, nfkc},
};
use std::collections::{BTreeSet, HashMap, HashSet};

pub fn language_cjk(c: char) -> bool {
    is_cjk(c)
        || matches!(c,'\u{ff66}'..='\u{ff9f}'|'\u{1100}'..='\u{11ff}'|'\u{3130}'..='\u{318f}'|'\u{d7a4}'..='\u{d7af}')
}
#[derive(Default)]
struct Branch {
    edges: HashMap<char, usize>,
    keys: BTreeSet<String>,
}
struct Trie {
    nodes: Vec<Branch>,
    alpha: bool,
    left: bool,
    right: bool,
}
impl Trie {
    fn new(alpha: bool, left: bool, right: bool) -> Self {
        Self {
            nodes: vec![Branch::default()],
            alpha,
            left,
            right,
        }
    }
    fn normalize_char(&self, c: char) -> char {
        if self.alpha {
            c.to_lowercase().next().unwrap_or(c)
        } else {
            c
        }
    }
    fn insert(&mut self, term: &str, original: &str) {
        let mut id = 0;
        for c in term.chars() {
            let c = self.normalize_char(c);
            if let Some(&next) = self.nodes[id].edges.get(&c) {
                id = next;
            } else {
                let next = self.nodes.len();
                self.nodes.push(Branch::default());
                self.nodes[id].edges.insert(c, next);
                id = next;
            }
        }
        self.nodes[id].keys.insert(original.to_owned());
    }
    fn matches(&self, text: &[char], node: usize, out: &mut Vec<Match>) {
        let mut start = 0;
        while start < text.len() {
            if self.left && start > 0 && is_word(text[start - 1]) {
                start += 1;
                continue;
            }
            let mut cursor = start;
            let mut id = 0;
            let mut last = None;
            while cursor < text.len() {
                let c = self.normalize_char(text[cursor]);
                let Some(&next) = self.nodes[id].edges.get(&c) else {
                    break;
                };
                id = next;
                cursor += 1;
                if !self.nodes[id].keys.is_empty()
                    && (!self.right || cursor == text.len() || !is_word(text[cursor]))
                {
                    last = Some((cursor, id));
                }
            }
            if let Some((end, id)) = last {
                // Python alpha_map looks up the matched substring via lower(),
                // so retain only original keys whose normalized lowercase agrees.
                let lower = if self.alpha {
                    Some(text[start..end].iter().collect::<String>().to_lowercase())
                } else {
                    None
                };
                for key in &self.nodes[id].keys {
                    if lower
                        .as_ref()
                        .is_some_and(|s| nfkc(key).to_lowercase() != *s)
                    {
                        continue;
                    }
                    out.push(Match {
                        node,
                        start,
                        end,
                        original: key.clone(),
                    });
                }
                start = end;
            } else {
                start += 1;
            }
        }
    }
}
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Match {
    pub node: usize,
    pub start: usize,
    pub end: usize,
    pub original: String,
}
/// Legacy candidate search, distinct from strict source-owned binding spans.
pub fn candidate_matches(keys: &[String], text: &str) -> HashSet<String> {
    let normalized = nfkc(text);
    let mut cjk = Trie::new(false, false, false);
    let mut alpha = Trie::new(true, true, true);
    for original in keys {
        if trim(original).is_empty() {
            continue;
        }
        let norm = nfkc(original);
        if norm.chars().any(language_cjk) {
            let clean: String = norm.chars().filter(|c| is_word(*c)).collect();
            if !clean.is_empty() {
                cjk.insert(&clean, original);
            }
        } else {
            alpha.insert(&norm, original);
        }
    }
    let wall: Vec<char> = normalized.chars().filter(|c| is_word(*c)).collect();
    let raw: Vec<char> = normalized.chars().collect();
    let mut found = Vec::new();
    cjk.matches(&wall, 0, &mut found);
    alpha.matches(&raw, 0, &mut found);
    found.into_iter().map(|m| m.original).collect()
}

pub struct Matcher {
    keys: HashSet<String>,
    groups: Vec<Trie>,
}
impl Matcher {
    pub fn new(keys: impl IntoIterator<Item = String>) -> Self {
        let keys = keys.into_iter().collect::<HashSet<_>>();
        let mut groups = vec![Trie::new(false, false, false)];
        for left in [false, true] {
            for right in [false, true] {
                groups.push(Trie::new(true, left, right));
            }
        }
        for original in &keys {
            if trim(original).is_empty() {
                continue;
            }
            let norm = nfkc(original);
            if norm.is_empty() {
                continue;
            }
            let index = if norm.chars().any(language_cjk) {
                0
            } else {
                1 + 2 * usize::from(norm.chars().next().is_some_and(is_word))
                    + usize::from(norm.chars().next_back().is_some_and(is_word))
            };
            groups[index].insert(&norm, original);
        }
        Self { keys, groups }
    }
    pub fn covers<'a>(&self, keys: impl IntoIterator<Item = &'a String>) -> bool {
        keys.into_iter().all(|k| self.keys.contains(k))
    }
    pub fn spans(&self, nodes: &[String]) -> Vec<Match> {
        let mut out = Vec::new();
        // Empty nodes are omitted before indexing, as in the Python service.
        for (i, node) in nodes.iter().filter(|n| !n.is_empty()).enumerate() {
            let text = nfkc(node).chars().collect::<Vec<_>>();
            for group in &self.groups {
                group.matches(&text, i, &mut out);
            }
        }
        out
    }
    pub fn exact(&self, nodes: &[String]) -> HashSet<String> {
        self.spans(nodes).into_iter().map(|m| m.original).collect()
    }
}
