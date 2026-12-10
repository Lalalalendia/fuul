//! Explicit translation preflight: current chapter snapshots and immutable session canon.
mod binding;
mod selection;
mod snapshots;

use super::{context_tasks::ContextRules, state::Queue};
use crate::Result;
use fuul_source_core::{chapter_context as c, glossary_discovery::OrderedObject, semantic_ledger};
use serde_json::{json, Value};

pub struct TranslationPreflight {
    pub glossary: OrderedObject,
    pub snapshots: Value,
    pub ledger: Value,
}

impl Queue {
    /// Build from the actual translation queue; no silent positional fallback,
    /// paid call, or mutation of the permanent glossary.
    pub fn prepare_translation_preflight(
        &self,
        rules: ContextRules<'_>,
        predecessors: &Value,
        now: f64,
    ) -> Result<TranslationPreflight> {
        if !predecessors.is_object() || !now.is_finite() {
            return Err("invalid translation preflight dependencies".into());
        }
        let paths = self.read(|conn| selection::chapters(conn, rules.epub))?;
        let snapshots = snapshots::load(rules, &paths, predecessors)?;
        let ledger = semantic_ledger::build(&snapshots, rules.glossary, &paths, 0.65, now)?;
        let scope = c::sha(&json!([rules.scope()?, ledger["ledger_fingerprint"]]).to_string());
        self.bind_translation_preflight(&scope, rules.project, &ledger)?;
        let glossary = semantic_ledger::merge_session(rules.glossary, &ledger);
        let snapshots = Value::Object(
            snapshots
                .into_iter()
                .map(|row| {
                    let path = row["chapter_path"]
                        .as_str()
                        .expect("validated chapter path")
                        .to_owned();
                    (path, row)
                })
                .collect(),
        );
        Ok(TranslationPreflight {
            glossary,
            snapshots,
            ledger,
        })
    }
}
