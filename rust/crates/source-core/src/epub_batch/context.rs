//! Project glossary authority and versions remain chapter-local in HTML batches.
use super::qa::lexical_gates;
use crate::{
    book_text::Result,
    chapter_context::{field, list},
    glossary_discovery::OrderedObject,
    glossary_matcher::Matcher,
    source_snapshot,
    translation_context::{self, Scope},
};
use serde_json::{json, Value};

/// A caller-owned snapshot of the current project context. No global mutable
/// glossary, file reads, API requests or implicit acceptance in this layer.
pub struct BatchGlossary<'a> {
    pub glossary: &'a OrderedObject,
    pub versions: &'a OrderedObject,
    pub folder: &'a str,
    pub authority: &'a Value,
    pub snapshots: &'a Value,
    pub enabled: bool,
    pub advisory_limit: i64,
}

impl BatchGlossary<'_> {
    fn matcher(&self) -> Matcher {
        Matcher::new(self.glossary.iter().map(|(key, _)| key.clone()))
    }

    fn compile(&self, path: &str, nodes: &[String], matcher: &Matcher) -> Result<Value> {
        let chapters = [path.to_owned()];
        translation_context::compile(
            &Scope {
                glossary: self.glossary,
                versions: self.versions,
                folder: self.folder,
                authority: self.authority,
                snapshots: self.snapshots,
                chapter_context_enabled: self.enabled,
                chapters: &chapters,
                nodes,
                advisory_limit: self.advisory_limit,
            },
            Some(matcher),
        )
    }

    /// Single-chapter prompt uses the same scoped compiler, without the
    /// batch wrapper or any neighboring chapter's binding.
    pub fn chapter_prompt(&self, path: &str, source: &str) -> Result<String> {
        let compiled = self.compile(path, &source_nodes(source), &self.matcher())?;
        translation_context::format(&compiled)
    }

    /// Original semantic auditor receives required, chapter-local canonical
    /// bindings only, with the original glossary lifecycle status.
    pub fn chapter_authority(&self, path: &str, source: &str) -> Result<Value> {
        let compiled = self.compile(path, &source_nodes(source), &self.matcher())?;
        let required = &compiled["required"];
        Ok(json!({
            "status": if list(required).is_empty() {"NO_CANONICAL_BINDINGS"} else {"HAS_CANONICAL_BINDINGS"},
            "glossary_status": compiled["authority_status"],
            "glossary_snapshot_hash": compiled["authority"]["snapshot_hash"],
            "required": required,
        }))
    }

    /// Same numbering and section boundaries as Python's batch prompt.
    pub fn prompt(&self, chapters: &[(String, String)]) -> Result<String> {
        let matcher = self.matcher();
        let mut sections = Vec::new();
        for (index, (path, source)) in chapters.iter().enumerate() {
            let nodes = source_nodes(source);
            let compiled = self.compile(path, &nodes, &matcher)?;
            let formatted = translation_context::format(&compiled)?;
            if !formatted.is_empty() {
                sections.push(format!(
                    "### BATCH CHAPTER {index} CONTEXT: {path}\n{formatted}"
                ));
            }
        }
        Ok(sections.join("\n\n"))
    }

    /// Assess each complete candidate against its own current chapter context.
    /// This does not certify the structural validator or publication provenance.
    pub fn apply(&self, prepared: &[Value], candidates: &mut [Value]) -> Result<()> {
        if prepared.len() != candidates.len() {
            return Err("batch context scope mismatch".into());
        }
        let matcher = self.matcher();
        for (source, candidate) in prepared.iter().zip(candidates) {
            let path = source["path"].as_str().ok_or("missing batch path")?;
            if candidate["path"] != path {
                return Err("batch context chapter order mismatch".into());
            }
            if candidate["structure"]["ok"] != true {
                candidate["terminology"] = json!({"status":"NOT_CHECKED_STRUCTURE"});
                continue;
            }
            if candidate["completeness"]["ok"] != true {
                candidate["terminology"] = json!({"status":"NOT_CHECKED_INCOMPLETE"});
                continue;
            }
            let body = source["cleaned_body"]
                .as_str()
                .ok_or("missing cleaned source body")?;
            let target = candidate["validated_body"]
                .as_str()
                .ok_or("missing candidate body")?;
            let report = self.check(path, body, target, &matcher)?;
            if report["status"] != "CHECKED" {
                candidate["restored_body"] = Value::Null;
            }
            candidate["terminology"] = report;
        }
        Ok(())
    }

    /// Apply the same project-local terminology gate to one repaired chapter.
    pub fn check_chapter(&self, path: &str, source: &str, target: &str) -> Result<Value> {
        self.check(path, source, target, &self.matcher())
    }

    fn check(&self, path: &str, source: &str, target: &str, matcher: &Matcher) -> Result<Value> {
        let nodes = source_nodes(source);
        let compiled = self.compile(path, &nodes, matcher)?;
        let exact = exact_slots(matcher, &nodes);
        // Original HTML batch has no coverage-v2 alignment assertion.
        let report = lexical_gates(source, target, &compiled, &exact, None);
        let authority = field(&compiled, "authority_status");
        let blocked = list(&report["findings"])
            .iter()
            .any(|finding| finding["blocking"] == true);
        let status = if blocked {
            "BLOCKED"
        } else if matches!(
            authority.as_str(),
            "READY" | "READY_WITH_WARNINGS" | "EMPTY_EXPECTED"
        ) {
            "CHECKED"
        } else {
            // Make unavailable authority visible, not a false quality pass.
            "AUTHORITY_UNAVAILABLE"
        };
        Ok(json!({"status":status,"authority_status":authority,"findings":report["findings"]}))
    }
}

fn source_nodes(source: &str) -> Vec<String> {
    let prepared = source_snapshot::prepare_source(source, "", "", None);
    list(&prepared["visible_text_nodes"])
        .iter()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect()
}

fn exact_slots(matcher: &Matcher, nodes: &[String]) -> Value {
    let mut by_term = serde_json::Map::<String, Value>::new();
    for span in matcher.spans(nodes) {
        let slots = by_term.entry(span.original).or_insert_with(|| json!([]));
        let slots = slots.as_array_mut().expect("slot array");
        let index = json!(span.node);
        if !slots.contains(&index) {
            slots.push(index);
        }
    }
    Value::Object(by_term)
}
