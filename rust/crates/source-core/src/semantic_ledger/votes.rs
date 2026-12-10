//! Weighted evidence, deterministic winner and diagnostic variants.
use crate::{
    book_text::trim, chapter_context as c, glossary_enforcement, translation_unicode::casefold,
};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet, HashSet};

pub(super) fn confidence(value: &Value) -> f64 {
    let n = match value {
        Value::Bool(v) => Some(if *v { 1.0 } else { 0.0 }),
        Value::String(s) => trim(s).parse::<f64>().ok(),
        _ => value.as_f64(),
    }
    .filter(|n| n.is_finite())
    .unwrap_or(0.75);
    (if n > 1.0 && n <= 100.0 { n / 100.0 } else { n }).clamp(0.0, 1.0)
}

fn rounded(n: f64) -> f64 {
    // Decimal formatting provides nearest-even rounding without scaling
    // the binary float across a tie.
    format!("{n:.4}").parse().unwrap_or(n)
}

#[derive(Default)]
struct Vote {
    score: f64,
    count: u64,
    chapters: BTreeSet<String>,
    kinds: BTreeMap<String, f64>,
    notes: Vec<String>,
    aliases: BTreeSet<String>,
}

impl Vote {
    fn add(&mut self, item: &Value, path: &str) {
        let conf = confidence(&item["confidence"]);
        self.score += conf;
        self.count += 1;
        if !path.is_empty() {
            self.chapters.insert(path.to_owned());
        }
        *self
            .kinds
            .entry(c::or_string(&item["kind"], "other"))
            .or_default() += conf;
        let note = c::field(item, "note");
        let note = trim(&note);
        if !note.is_empty() && !self.notes.iter().any(|n| n == note) {
            self.notes.push(note.to_owned());
        }
        for alias in c::list(&item["aliases"]) {
            let alias = c::or_string(alias, "");
            let alias = trim(&alias);
            if !alias.is_empty() {
                self.aliases.insert(alias.to_owned());
            }
        }
    }

    fn kind(&self) -> &str {
        self.kinds
            .iter()
            .min_by(|a, b| b.1.total_cmp(a.1).then_with(|| a.0.cmp(b.0)))
            .map(|(kind, _)| kind.as_str())
            .unwrap_or("other")
    }

    fn public(&self, target: &str) -> Value {
        json!({"target":target,"score":rounded(self.score),"count":self.count,"chapters":self.chapters})
    }

    fn binding(&self, source: &str, target: &str, variants: &[Value]) -> Value {
        let kind = self.kind();
        let mut parts = Vec::new();
        if kind != "other" && !kind.is_empty() {
            parts.push(format!("type={kind}"));
        }
        if let Some(note) = self.notes.first() {
            parts.push(note.clone());
        }
        let note = parts.join("; ");
        let provenance = json!({"source":"semantic_preflight","semantic_kind":kind,
            "chapters":self.chapters,"evidence_count":self.count,
            "confidence":rounded(self.score / self.count.max(1) as f64),
            "aliases":self.aliases,"variants":variants});
        let enforcement = glossary_enforcement::infer(source, &note, &provenance, kind, "");
        json!({"original":source,"rus":target,"note":note,"authority":"session_canonical",
            "scope":"session","enforcement":enforcement,"provenance":provenance})
    }
}

#[derive(Default)]
pub(super) struct Collector {
    votes: BTreeMap<String, BTreeMap<String, Vote>>,
    suspicious: Vec<Value>,
}

impl Collector {
    pub(super) fn observe(&mut self, snapshot: &Value, path: &str, authoritative: &HashSet<&str>) {
        for item in c::list(&snapshot["semantic_terms"]) {
            let source = c::field(item, "source");
            let target = c::field(item, "suggested_ru");
            let (source, target) = (trim(&source), trim(&target));
            if source.is_empty() || target.is_empty() || authoritative.contains(source) {
                continue;
            }
            if c::truthy(&item["suspicious_source"]) {
                self.suspicious
                    .push(json!({"source":source,"suggested_ru":target,
                    "chapter_path":path,"reason":"suspicious_source_codepoint"}));
                continue;
            }
            self.votes
                .entry(source.to_owned())
                .or_default()
                .entry(target.to_owned())
                .or_default()
                .add(item, path);
        }
    }

    pub(super) fn reduce(self, minimum: f64) -> (Map<String, Value>, Vec<Value>, Vec<Value>) {
        let mut sources = self.votes.into_iter().collect::<Vec<_>>();
        sources.sort_by(|a, b| (casefold(&a.0), &a.0).cmp(&(casefold(&b.0), &b.0)));
        let mut bindings = Map::new();
        let mut conflicts = Vec::new();
        for (source, variants) in sources {
            let mut ranked = variants.into_iter().collect::<Vec<_>>();
            ranked.sort_by(|a, b| {
                b.1.score
                    .total_cmp(&a.1.score)
                    .then_with(|| b.1.count.cmp(&a.1.count))
                    .then_with(|| (casefold(&a.0), &a.0).cmp(&(casefold(&b.0), &b.0)))
            });
            let (target, winner) = &ranked[0];
            if winner.score / (winner.count.max(1) as f64) < minimum {
                continue;
            }
            let variants = ranked.iter().map(|(t, v)| v.public(t)).collect::<Vec<_>>();
            if variants.len() > 1 {
                conflicts.push(json!({"source":source,"winner":target,"variants":variants}));
            }
            bindings.insert(source.clone(), winner.binding(&source, target, &variants));
        }
        (bindings, conflicts, self.suspicious)
    }
}
