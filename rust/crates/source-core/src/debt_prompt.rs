//! Original debt pack prompt; ordered fields preserve the Python wire layout.
use crate::{
    book_text::Result,
    chapter_context::{field, first, list, truthy},
};
use serde::{ser::SerializeMap, Serialize, Serializer};
use serde_json::Value;

struct Job<'a> {
    debt_id: String,
    kind: String,
    atom_ids: &'a [Value],
    render_domain_ids: &'a [Value],
    source_texts: &'a [Value],
    current_translation: String,
    left_source_context: String,
    left_target_context: String,
    right_source_context: String,
    right_target_context: String,
    editable_window_expanded: Option<bool>,
}

impl Serialize for Job<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> std::result::Result<S::Ok, S::Error> {
        let mut map = serializer.serialize_map(Some(
            10 + usize::from(self.editable_window_expanded.is_some()),
        ))?;
        map.serialize_entry("debt_id", &self.debt_id)?;
        map.serialize_entry("kind", &self.kind)?;
        map.serialize_entry("atom_ids", self.atom_ids)?;
        map.serialize_entry("render_domain_ids", self.render_domain_ids)?;
        map.serialize_entry("source_texts", self.source_texts)?;
        map.serialize_entry("current_translation", &self.current_translation)?;
        map.serialize_entry("left_source_context", &self.left_source_context)?;
        map.serialize_entry("left_target_context", &self.left_target_context)?;
        map.serialize_entry("right_source_context", &self.right_source_context)?;
        map.serialize_entry("right_target_context", &self.right_target_context)?;
        if let Some(expanded) = self.editable_window_expanded {
            map.serialize_entry("editable_window_expanded", &expanded)?;
        }
        map.end()
    }
}

fn job(item: &Value) -> Job<'_> {
    let payload = &item["payload"];
    let expanded = [
        "editable_window_expanded",
        "alignment_window_expanded",
        "missing_window_expanded",
    ]
    .iter()
    .any(|key| truthy(&payload[*key]));
    Job {
        debt_id: field(item, "work_id"),
        kind: field(item, "kind"),
        atom_ids: list(&payload["atom_ids"]),
        render_domain_ids: list(&payload["render_domain_ids"]),
        source_texts: list(&payload["source_texts"]),
        current_translation: field(payload, "current_translation"),
        left_source_context: first(payload, &["left_source_context", "left_context"], ""),
        left_target_context: field(payload, "left_target_context"),
        right_source_context: first(payload, &["right_source_context", "right_context"], ""),
        right_target_context: field(payload, "right_target_context"),
        editable_window_expanded: expanded.then_some(true),
    }
}

const ALIGNMENT: &str = r#"ALIGNMENT jobs already contain translated meaning in current_translation. Redistribute it across the exact atom_ids; if current_translation demonstrably lacks source meaning, restore that meaning from source_texts. Return one segment per atom_id. If editable_window_expanded=true, every listed atom_id is editable: neighbor target text was intentionally moved into current_translation after a boundary echo, so redistribute it inside this expanded scope. Only left/right context fields remain READ-ONLY."#;
const COMPLETENESS: &str = r#"COMPLETENESS jobs are already covered structurally, but current_translation is deterministically incomplete, meaningless, or abnormally short for the requested source_texts. Retranslate the requested source_texts completely; use current_translation only as context and do not preserve omissions. Return coverage only for the requested atom_ids."#;
const MISSING: &str = r#"MISSING jobs normally contain uncovered source atoms: translate only those source_texts. When editable_window_expanded=true, a boundary CONTEXT_ECHO proved that missing meaning is physically attached to a neighboring target segment; the listed atom_ids are then the complete editable repair scope and current_translation intentionally contains that moved neighbor target. Redistribute/translate only inside the listed atom_ids and cover every listed atom exactly once; only left/right context remains READ-ONLY."#;
const FIXED: &str = r#"Each debt_id is independent. Never move text between debt_id values.
render_domain_ids is aligned 1:1 with atom_ids and is a HARD DOM boundary. A TARGET_SEGMENT may cover multiple adjacent atom_ids only when all of them have the same non-empty render_domain_id. Never merge across different or empty render_domain_id values.
Do not move attribution, speaker tags, action beats, short replies, or punctuation-bearing narration across atom boundaries. If such text has its own source atom, keep its meaning inside that atom even when Russian literary word order would normally attach it to the neighboring dialogue line.
left/right source+target context is READ-ONLY style/continuity context. Never copy, repeat, paraphrase, or return those neighbor target lines.
current_translation is the OLD text for the requested scope. Return a REPLACEMENT for the requested atom_ids, never old+new alternatives and never an appended second version.
For every debt_id cover every requested atom_id exactly once and no other atom IDs.
Return ONLY compact JSONL, one object per debt_id: {"debt_id":"...","segments":[{"segment_id":"...","covers":["000001"],"translation":"..."}]}.
No HTML, Markdown, commentary, source-language residue, or empty translations.

"#;

pub fn build(pack: &Value, glossary: &str, style: &str) -> Result<String> {
    let mode = match pack["kind"].as_str().unwrap_or("") {
        "alignment" => ALIGNMENT,
        "completeness" => COMPLETENESS,
        _ => MISSING,
    };
    let jobs: Vec<_> = list(&pack["items"]).iter().map(job).collect();
    let data = serde_json::to_string(&jobs)?;
    Ok(format!("You are a Russian literary translation recovery engine.\n{mode}\n{FIXED}STYLE_GUIDANCE:\n{style}\n\nGLOSSARY_CONTEXT:\n{glossary}\n\nREPAIR_JOBS_JSON:\n{data}"))
}
