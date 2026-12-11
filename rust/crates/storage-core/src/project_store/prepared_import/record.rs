//! Validate all selections and make conflict decisions without writes.
use crate::{project_store::base::clean, Result};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

pub(super) struct Record<'a> {
    pub index: i64,
    pub title: String,
    pub text: &'a str,
    pub html: &'a str,
    replace: bool,
    expected: &'a str,
}

fn field<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn parse(row: &Value) -> Result<Record<'_>> {
    let index = row["chapter_index"]
        .as_i64()
        .filter(|n| *n > 0)
        .ok_or("invalid ready chapter index")?;
    let text = clean(field(row, "translated_text"));
    let html = clean(field(row, "translated_html"));
    if text.is_empty() || html.is_empty() {
        return Err("empty prepared translation text or HTML".into());
    }
    let title = clean(field(row, "chapter_title"));
    let replace = match clean(field(row, "on_conflict"))
        .to_ascii_lowercase()
        .as_str()
    {
        "" | "skip" => false,
        "replace" => true,
        _ => return Err("unknown prepared translation conflict decision".into()),
    };
    Ok(Record {
        index,
        title: if title.is_empty() {
            format!("Глава {index}")
        } else {
            title.into()
        },
        text,
        html,
        replace,
        expected: field(row, "expected_translation_hash"),
    })
}

pub(super) fn records(items: &[Value]) -> Result<Vec<Record<'_>>> {
    let mut indexes = BTreeSet::new();
    let mut rows = Vec::with_capacity(items.len());
    for row in items {
        let item = parse(row)?;
        if !indexes.insert(item.index) {
            return Err("duplicate prepared translation chapter index".into());
        }
        rows.push(item);
    }
    Ok(rows)
}

pub(super) enum Decision {
    Published,
    Unchanged,
    Skip,
    Write,
}

pub(super) fn classify(item: &Record<'_>, old: &Value) -> Result<Decision> {
    if matches!(
        old["publish_status"].as_str(),
        Some("published" | "publishing")
    ) {
        return Ok(Decision::Published);
    }
    let text = field(old, "translated_text");
    let html = field(old, "translated_html");
    if clean(text).is_empty() && clean(html).is_empty() {
        return Ok(Decision::Write);
    }
    if text == item.text {
        return Ok(Decision::Unchanged);
    }
    if !item.replace {
        return Ok(Decision::Skip);
    }
    let actual = format!("{:x}", Sha256::digest(text.as_bytes()));
    if item.expected != actual {
        return Err(format!(
            "Перевод главы #{} изменился после предпросмотра",
            item.index
        )
        .into());
    }
    Ok(Decision::Write)
}
