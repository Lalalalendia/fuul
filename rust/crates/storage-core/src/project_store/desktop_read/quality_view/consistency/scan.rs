//! Aggregate connected alignment groups, counting shared target fragments once.
use crate::Result;
use fuul_source_core::{epub_batch::CanonicalMatcher, glossary_matcher::Matcher};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet, HashMap};

const EVIDENCE_LIMIT: usize = 12_000;
const PER_TERM_LIMIT: usize = 200;
const MATCH_LIMIT: usize = 2_000_000;

fn text<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn excerpt(s: &str) -> String {
    s.chars().take(180).collect()
}

fn root(parents: &mut [usize], mut i: usize) -> usize {
    while parents[i] != i {
        parents[i] = parents[parents[i]];
        i = parents[i];
    }
    i
}

#[derive(Default)]
struct Group {
    sources: BTreeMap<usize, String>,
    targets: Vec<String>,
}

fn groups(edges: &[Value]) -> Vec<Group> {
    let mut units = HashMap::new();
    let mut fragments = HashMap::new();
    let mut parents = Vec::new();
    for edge in edges {
        let unit = text(edge, "source_unit_id");
        let index = *units.entry(unit).or_insert_with(|| {
            let i = parents.len();
            parents.push(i);
            i
        });
        let fragment = text(edge, "target_fragment_id");
        if let Some(previous) = fragments.insert(fragment, index) {
            let a = root(&mut parents, index);
            let b = root(&mut parents, previous);
            parents[a] = b;
        }
    }
    let mut result = BTreeMap::<usize, Group>::new();
    let mut seen = BTreeSet::new();
    for edge in edges {
        let index = units[text(edge, "source_unit_id")];
        let group = result.entry(root(&mut parents, index)).or_default();
        group
            .sources
            .entry(index)
            .or_insert_with(|| text(edge, "source_text").into());
        if seen.insert(text(edge, "target_fragment_id")) {
            group.targets.push(text(edge, "translated_text").into());
        }
    }
    result.into_values().collect()
}

struct Term {
    original: String,
    canonical: String,
    matcher: CanonicalMatcher,
    excluded: bool,
    total: usize,
    matched: usize,
    forms: BTreeMap<String, usize>,
    chapters: BTreeSet<(i64, i64)>,
    evidence: Vec<Value>,
    omitted: usize,
}

pub(super) struct Scanner {
    matcher: Matcher,
    terms: BTreeMap<String, Term>,
    evidence: usize,
    matches: usize,
}

impl Scanner {
    pub(super) fn new(rows: &[Value], versioned: &BTreeSet<String>) -> Result<Self> {
        let mut terms = BTreeMap::new();
        for row in rows {
            let original = text(row, "original").trim().to_owned();
            let canonical = text(row, "rus").trim().to_owned();
            if original.is_empty()
                || original.chars().count() > 256
                || canonical.chars().count() > 256
            {
                return Err("invalid consistency term length".into());
            }
            let excluded = canonical.is_empty() || versioned.contains(&original);
            let term = Term {
                matcher: CanonicalMatcher::new(&canonical),
                original: original.clone(),
                canonical,
                excluded,
                total: 0,
                matched: 0,
                forms: BTreeMap::new(),
                chapters: BTreeSet::new(),
                evidence: Vec::new(),
                omitted: 0,
            };
            if terms.insert(original, term).is_some() {
                return Err("duplicate consistency term".into());
            }
        }
        let matcher = Matcher::new(terms.keys().cloned());
        Ok(Self {
            matcher,
            terms,
            evidence: 0,
            matches: 0,
        })
    }

    pub(super) fn chapter(&mut self, row: &Value, edges: &[Value]) -> Result<()> {
        let source = row["source"].as_i64().ok_or("missing source")?;
        let chapter = row["chapter_index"].as_i64().ok_or("missing chapter")?;
        for group in groups(edges) {
            let sources = group.sources.into_values().collect::<Vec<_>>();
            let target = group.targets.join(" ");
            let mut occurrences = BTreeMap::<String, usize>::new();
            for hit in self.matcher.spans(&sources) {
                *occurrences.entry(hit.original).or_default() += 1;
                self.matches += 1;
                if self.matches > MATCH_LIMIT {
                    return Err("consistency match limit exceeded".into());
                }
            }
            for (key, count) in occurrences {
                let term = self.terms.get_mut(&key).ok_or("unknown matched term")?;
                if term.excluded {
                    continue;
                }
                let forms = term.matcher.surfaces(&target);
                let matched = forms.len().min(count);
                term.total += count;
                term.matched += matched;
                term.chapters.insert((source, chapter));
                for form in forms.iter().take(matched) {
                    if term.forms.len() < 64 || term.forms.contains_key(form) {
                        *term.forms.entry(form.clone()).or_default() += 1;
                    }
                }
                if self.evidence < EVIDENCE_LIMIT && term.evidence.len() < PER_TERM_LIMIT {
                    term.evidence.push(json!({
                        "source":source,"chapter":chapter,
                        "status":if matched==count {"matched"} else {"review"},
                        "original_excerpt":excerpt(&sources.join(" ")),
                        "translation_excerpt":excerpt(&target),
                        "form":excerpt(&forms.into_iter().take(matched).collect::<Vec<_>>().join(", ")),
                        "occurrences":count,"matched":matched
                    }));
                    self.evidence += 1;
                } else {
                    term.omitted += 1;
                }
            }
        }
        Ok(())
    }

    pub(super) fn finish(self) -> Vec<Value> {
        let mut rows = self
            .terms
            .into_values()
            .map(|term| {
                let status = if term.excluded {
                    "excluded"
                } else if term.total == 0 {
                    "not_observed"
                } else if term.matched < term.total {
                    "review"
                } else {
                    "matched"
                };
                let forms = term
                    .forms
                    .into_iter()
                    .map(|(form, count)| json!({"form":form,"count":count}))
                    .collect::<Vec<_>>();
                json!({
                    "original":term.original,"canonical":term.canonical,"status":status,
                    "occurrences":term.total,"matched":term.matched,
                    "review":term.total-term.matched,"chapters":term.chapters.len(),
                    "forms":forms,"evidence":term.evidence,"omitted":term.omitted
                })
            })
            .collect::<Vec<_>>();
        rows.sort_by_key(|row| match row["status"].as_str() {
            Some("review") => 0,
            Some("matched") => 1,
            Some("not_observed") => 2,
            _ => 3,
        });
        rows
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_targets_count_once_and_nested_terms_do_not_double_count() {
        let rows = vec![
            json!({"original":"世界樹","rus":"Древо Мира"}),
            json!({"original":"樹","rus":"Дерево"}),
        ];
        let mut scanner = Scanner::new(&rows, &BTreeSet::new()).unwrap();
        let chapter = json!({"source":1,"chapter_index":2});
        let edges = vec![
            json!({"source_unit_id":"a","target_fragment_id":"x","source_text":"世界樹","translated_text":"У Древа Мира."}),
            json!({"source_unit_id":"b","target_fragment_id":"x","source_text":"世界樹","translated_text":"У Древа Мира."}),
        ];
        scanner.chapter(&chapter, &edges).unwrap();
        let result = scanner.finish();
        assert_eq!(result[0]["original"], "世界樹");
        assert_eq!(result[0]["occurrences"], 2);
        assert_eq!(result[0]["matched"], 1);
        assert_eq!(result[0]["status"], "review");
        assert_eq!(result[1]["status"], "not_observed");
    }

    #[test]
    fn versioned_terms_are_not_judged_by_global_canonical() {
        let rows = vec![json!({"original":"世界樹","rus":"Древо Мира"})];
        let mut scanner = Scanner::new(&rows, &BTreeSet::from(["世界樹".into()])).unwrap();
        scanner.chapter(&json!({"source":1,"chapter_index":1}), &[
            json!({"source_unit_id":"a","target_fragment_id":"x","source_text":"世界樹","translated_text":"Мировое дерево."}),
        ]).unwrap();
        assert_eq!(scanner.finish()[0]["status"], "excluded");
    }
}
