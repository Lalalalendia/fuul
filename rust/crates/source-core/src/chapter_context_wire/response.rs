//! Accept explicit document identity across common provider wrappers only.
use super::{salvage, terms};
use crate::{
    book_text::{trim, Result},
    chapter_context::{field, normalize_model, path, predecessor, MODEL_FIELDS},
    epub_batch::clean_provider,
};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

pub fn decode_response(raw: &str, partial: bool, network_partial: bool) -> Result<(Value, bool)> {
    if network_partial {
        return Err("network partial context response".into());
    }
    let text = clean_provider(raw, false);
    match serde_json::from_str::<Value>(&text) {
        Ok(value) if value.is_object() || value.is_array() => Ok((value, partial)),
        Ok(_) => Err("context response must have explicit chapter identities".into()),
        Err(_) => Ok((salvage::salvage(&text)?, true)),
    }
}

struct Identities {
    ids: HashSet<String>,
    paths: HashMap<String, String>,
}

impl Identities {
    fn new(documents: &[Value]) -> Result<Self> {
        let mut ids = HashSet::new();
        let mut paths = HashMap::new();
        for doc in documents {
            let id = field(doc, "id");
            let chapter = path(&field(doc, "chapter_path"));
            if id.is_empty()
                || chapter.is_empty()
                || !ids.insert(id.clone())
                || paths.insert(chapter, id).is_some()
            {
                return Err("duplicate or empty context identity".into());
            }
        }
        Ok(Self { ids, paths })
    }

    fn key(&self, key: &str) -> Option<String> {
        let key = trim(key);
        if self.ids.contains(key) {
            Some(key.to_owned())
        } else {
            self.paths.get(&path(key)).cloned()
        }
    }

    fn explicit(&self, value: &Value) -> Option<String> {
        for key in ["id", "document_id", "documentId", "chapter_id", "chapterId"] {
            let raw = field(value, key);
            let id = trim(&raw);
            if self.ids.contains(id) {
                return Some(id.to_owned());
            }
        }
        for key in [
            "chapter_path",
            "chapterPath",
            "document_path",
            "documentPath",
            "path",
        ] {
            let raw = field(value, key);
            if let Some(id) = self.paths.get(&path(trim(&raw))) {
                return Some(id.clone());
            }
        }
        None
    }
}

fn context(value: &Value) -> Option<Value> {
    let fields = value.as_object()?;
    for key in ["context", "chapter_context", "chapterContext"] {
        if let Some(mut nested) = value[key].as_object().cloned() {
            if let Some(terms) = fields.get("semantic_terms") {
                nested
                    .entry("semantic_terms")
                    .or_insert_with(|| terms.clone());
            }
            return Some(Value::Object(nested));
        }
    }
    MODEL_FIELDS
        .iter()
        .any(|key| fields.contains_key(*key))
        .then(|| value.clone())
}

fn observe(found: &mut HashMap<String, Value>, id: Option<String>, row: Option<Value>) {
    if let (Some(id), Some(row)) = (id, row) {
        found.entry(id).or_insert(row);
    }
}

fn visit(node: &Value, depth: usize, ids: &Identities, found: &mut HashMap<String, Value>) {
    if depth > 4 {
        return;
    }
    if let Some(rows) = node.as_array() {
        for row in rows.iter().filter(|v| v.is_object()) {
            observe(found, ids.explicit(row), context(row));
            visit(row, depth + 1, ids, found);
        }
    } else if let Some(fields) = node.as_object() {
        for (key, value) in fields {
            observe(found, ids.key(key), context(value));
        }
        observe(found, ids.explicit(node), context(node));
        for value in fields.values() {
            if value.is_object() || value.is_array() {
                visit(value, depth + 1, ids, found);
            }
        }
    }
}

pub fn validate_response(
    payload: &Value,
    documents: &[Value],
) -> Result<(Vec<Value>, Vec<String>)> {
    if !payload.is_object() && !payload.is_array() {
        return Err("context response must be an object or array".into());
    }
    let ids = Identities::new(documents)?;
    let mut found = HashMap::new();
    visit(payload, 0, &ids, &mut found);
    let mut valid = Vec::new();
    let mut missing = Vec::new();
    for doc in documents {
        let id = field(doc, "id");
        let Some(row) = found.remove(&id) else {
            missing.push(id);
            continue;
        };
        let normalized = normalize_model(&row)?;
        let semantic = terms::normalize_terms(&row["semantic_terms"], &field(doc, "text"));
        valid.push(json!({"id":id,"chapter_path":doc["chapter_path"],
            "source_hash":doc["source_hash"],"predecessor":predecessor(&doc["predecessor"]),
            "context":normalized,"semantic_terms":semantic}));
    }
    Ok((valid, missing))
}
