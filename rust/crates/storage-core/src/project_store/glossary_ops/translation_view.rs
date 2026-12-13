//! Strict project glossary input, not the forgiving card display or a writer.
use super::{card_view, mirror, rows};
use crate::{
    project_store::{desktop_read::chapter_view, fixture_write::ChapterIdentity},
    Result,
};
use fuul_source_core::{chapter_context::sha, glossary_discovery::OrderedObject};
use serde_json::{json, Value};
use std::{collections::BTreeSet, fs, path::Path};

pub struct ProjectGlossary {
    rows: Vec<Value>,
    versions: OrderedObject,
    revision: String,
    origin: &'static str,
}

fn version_map(db: &Path, project: i64) -> Result<OrderedObject> {
    let Some(folder) = card_view::checked_folder(db, project)? else {
        return Ok(Vec::new());
    };
    let path = folder.join("glossary_versions.json");
    if !card_view::file_present(&path)? {
        return Ok(Vec::new());
    }
    let raw = fs::read_to_string(path)?;
    if raw.len() > 2 * 1024 * 1024 {
        return Err("oversized glossary version map".into());
    }
    let versions = fuul_source_core::glossary_discovery::parse_object(&raw)?;
    for (term, rules) in &versions {
        if term.trim().is_empty() {
            return Err("invalid glossary version term".into());
        }
        let rules = rules.as_array().ok_or("invalid glossary version rules")?;
        for rule in rules {
            let scope = rule["scope"]
                .as_array()
                .ok_or("invalid glossary version scope")?;
            if scope.iter().any(|path| path.as_str().is_none()) || !rule["override"].is_object() {
                return Err("invalid glossary version rule".into());
            }
        }
    }
    Ok(versions)
}

fn canonical_rows(raw: &[Value]) -> Result<Vec<Value>> {
    let mut seen = BTreeSet::new();
    let mut result = Vec::new();
    for (row, fields) in raw.iter().zip(mirror::normalized(raw)?) {
        let original = fields["original"].as_str().ok_or("missing source term")?;
        if !seen.insert(original.trim().to_owned()) {
            return Err("ambiguous duplicate project glossary term".into());
        }
        let mut row = row.clone();
        for name in ["original", "rus", "note"] {
            row[name] = fields[name].clone();
        }
        result.push(row);
    }
    Ok(result)
}

impl ProjectGlossary {
    pub fn load(db: &Path, key: ChapterIdentity) -> Result<Self> {
        let conn = crate::open_read_only(db)?;
        let tx = conn.unchecked_transaction()?;
        chapter_view::source_row(&tx, key.account, key.project, key.source, key.chapter)?;
        let sql = rows(&tx, key.project)?;
        let file = card_view::checked_rows(db, key.project)?;
        let versions = version_map(db, key.project)?;
        if !file.is_empty() && !sql.is_empty() && mirror::signature(&file) != mirror::signature(&sql)
        {
            return Err("project glossary JSON and SQLite disagree".into());
        }
        let origin = if file.is_empty() { "sqlite" } else { "json" };
        let rows = canonical_rows(if file.is_empty() { &sql } else { &file })?;
        let payload = json!([
            key.account, key.project, key.source, key.chapter, sql, file, versions
        ])
        .to_string();
        if rows.len() > 4096 || versions.len() > 4096 || payload.len() > 4 * 1024 * 1024 {
            return Err("oversized project glossary review".into());
        }
        tx.commit()?;
        Ok(Self {
            rows,
            versions,
            revision: sha(&payload),
            origin,
        })
    }

    pub fn rows(&self) -> &[Value] {
        &self.rows
    }

    pub fn versions(&self) -> &OrderedObject {
        &self.versions
    }

    pub fn revision(&self) -> &str {
        &self.revision
    }

    pub fn summary(&self) -> Value {
        json!({
            "revision":self.revision,"origin":self.origin,
            "terms":self.rows.len(),"versioned_terms":self.versions.len()
        })
    }
}
