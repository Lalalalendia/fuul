//! Preserve earliest occurrence; prefer additional evidence from other chapters.
use crate::book_text::Result;
use serde_json::{json, Value};
use std::collections::HashSet;

fn field<'a>(candidate: &'a Value, key: &str) -> &'a str {
    candidate[key].as_str().unwrap_or("")
}

struct Contexts {
    seen: HashSet<(String, String)>,
    chapters: HashSet<String>,
    additional: Vec<Value>,
}

impl Contexts {
    fn new(primary: &Value) -> Self {
        let chapter = field(primary, "chapter_path").to_owned();
        let evidence = field(primary, "evidence").to_owned();
        Self {
            seen: HashSet::from([(chapter.clone(), evidence)]),
            chapters: (!chapter.is_empty())
                .then_some(chapter)
                .into_iter()
                .collect(),
            additional: Vec::new(),
        }
    }

    fn append(&mut self, candidate: &Value) {
        let chapter = field(candidate, "chapter_path");
        let evidence = field(candidate, "evidence");
        if evidence.is_empty() || !self.seen.insert((chapter.to_owned(), evidence.to_owned())) {
            return;
        }
        if !chapter.is_empty() {
            self.chapters.insert(chapter.to_owned());
        }
        self.additional.push(
            json!({"type":field(candidate,"type"),"evidence":evidence,"chapter_path":chapter}),
        );
    }

    fn fill(&mut self, occurrences: &[(Value, bool)], distinct_chapters: bool) {
        for (candidate, _) in occurrences {
            if self.additional.len() == 2 {
                break;
            }
            let chapter = field(candidate, "chapter_path");
            if distinct_chapters && (chapter.is_empty() || self.chapters.contains(chapter)) {
                continue;
            }
            self.append(candidate);
        }
    }
}

pub fn merge_occurrences(occurrences: &[(Value, bool)]) -> Result<(Value, bool)> {
    let Some((primary, _)) = occurrences.first() else {
        return Err("empty glossary evidence group".into());
    };
    if !primary.is_object() {
        return Err("invalid glossary evidence candidate".into());
    }
    let mut contexts = Contexts::new(primary);
    contexts.fill(&occurrences[1..], true);
    contexts.fill(&occurrences[1..], false);
    let mut merged = primary.clone();
    if !contexts.additional.is_empty() {
        merged["additional_evidence"] = json!(contexts.additional);
    }
    Ok((merged, occurrences.iter().any(|(_, partial)| *partial)))
}
