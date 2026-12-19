//! Parse only catalogue metadata and visible paragraph snapshots from a normal browser.
use super::toc::TocEntry;
use regex::Regex;
use serde_json::Value;
use std::{collections::BTreeMap, sync::OnceLock};

type Result<T> = std::result::Result<T, &'static str>;

pub struct FictionText {
    pub title: String,
    pub text: String,
}

fn normal(value: &str) -> String {
    value.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn slug_valid(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 128
        && value
            .bytes()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
}

fn resolve<'a>(payload: &'a [Value], value: &Value) -> Result<&'a Value> {
    let index = value.as_u64().ok_or("fiction_invalid_reference")?;
    let index = usize::try_from(index).map_err(|_| "fiction_invalid_reference")?;
    payload.get(index).ok_or("fiction_invalid_reference")
}

fn count(value: &str) -> Result<usize> {
    static COUNT: OnceLock<Regex> = OnceLock::new();
    let re = COUNT.get_or_init(|| {
        Regex::new(r"(?i)^\s*([0-9][0-9,]*)\s+chapters?(?:\s+available)?\s*$").unwrap()
    });
    let matched = re.captures(value).ok_or("fiction_missing_visible_count")?;
    let n = matched[1]
        .replace(',', "")
        .parse::<usize>()
        .map_err(|_| "fiction_invalid_count")?;
    if n == 0 || n > 5000 {
        return Err("fiction_catalog_limit");
    }
    Ok(n)
}

fn catalogue_refs<'a>(payload: &'a [Value], slug: &str) -> Result<&'a [Value]> {
    let key = format!("novel-chapters-{slug}");
    let mut found = None;
    for item in payload.iter().filter_map(Value::as_object) {
        for (name, value) in item {
            // Cache namespace may change, but the complete final key must match.
            if name != &key && !name.ends_with(&format!(":{key}")) {
                continue;
            }
            let wrapper = resolve(payload, value)?;
            let listing = resolve(payload, &wrapper["list"])?;
            let refs = resolve(payload, &listing["chapters"])?
                .as_array()
                .ok_or("fiction_missing_catalog")?;
            if found.is_some_and(|previous: &[Value]| previous != refs) {
                return Err("fiction_ambiguous_catalog");
            }
            found = Some(refs.as_slice());
        }
    }
    found.ok_or("fiction_missing_catalog")
}

fn chapter_id(value: &Value) -> Result<String> {
    let id = if let Some(text) = value.as_str() {
        text.to_owned()
    } else {
        value
            .as_u64()
            .ok_or("fiction_invalid_chapter_id")?
            .to_string()
    };
    if id.is_empty()
        || id.len() > 20
        || !id.bytes().all(|c| c.is_ascii_digit())
        || id.starts_with('0')
    {
        return Err("fiction_invalid_chapter_id");
    }
    Ok(id)
}

fn row(payload: &[Value], reference: &Value, slug: &str) -> Result<TocEntry> {
    let row = resolve(payload, reference)?;
    let id = chapter_id(resolve(payload, &row["chapter_id"])?)?;
    let title = normal(
        resolve(payload, &row["title"])?
            .as_str()
            .ok_or("fiction_invalid_title")?,
    );
    if title.is_empty() || title.len() > 1024 {
        return Err("fiction_invalid_title");
    }
    Ok(TocEntry {
        title,
        url: format!("https://fictionzone.net/novel/{slug}/{id}"),
    })
}

/// The visible count must equal the unique catalogue entries; no fallback to
/// a latest-chapter link or to another novel's cache.
pub fn fiction_catalog(slug: &str, visible_count: &str, raw: &str) -> Result<Vec<TocEntry>> {
    if !slug_valid(slug) || raw.len() > 8 * 1024 * 1024 {
        return Err("fiction_invalid_catalog_input");
    }
    let expected = count(visible_count)?;
    let payload: Vec<Value> =
        serde_json::from_str(raw).map_err(|_| "fiction_invalid_catalog_json")?;
    let refs = catalogue_refs(&payload, slug)?;
    let mut rows = Vec::new();
    let mut seen = BTreeMap::new();
    for reference in refs {
        let row = row(&payload, reference, slug)?;
        if let Some(title) = seen.get(&row.url) {
            if title != &row.title {
                return Err("fiction_conflicting_chapter");
            }
            continue;
        }
        seen.insert(row.url.clone(), row.title.clone());
        rows.push(row);
        if rows.len() > expected {
            return Err("fiction_inconsistent_catalog_count");
        }
    }
    if rows.len() != expected {
        return Err("fiction_incomplete_catalog");
    }
    Ok(rows)
}

/// Snapshot contract: one visible title, full visible paragraphs, no login
/// overlay or content restriction. Never read hidden chapter data from Nuxt.
pub fn fiction_chapter(snapshot: &Value, expected_title: &str) -> Result<FictionText> {
    if snapshot["blocked"] != false || snapshot["restricted"] != false {
        return Err("fiction_access_restricted");
    }
    let title = normal(snapshot["title"].as_str().ok_or("fiction_missing_title")?);
    if title.is_empty() || title != normal(expected_title) {
        return Err("fiction_unconfirmed_title");
    }
    let paragraphs = snapshot["paragraphs"]
        .as_array()
        .ok_or("fiction_missing_body")?;
    let mut parts = Vec::new();
    let mut size = 0usize;
    for paragraph in paragraphs {
        let text = paragraph
            .as_str()
            .ok_or("fiction_invalid_paragraph")?
            .trim();
        if !text.is_empty() {
            size = size.saturating_add(text.len() + 2);
            if size > 2 * 1024 * 1024 {
                return Err("fiction_body_limit");
            }
            parts.push(text);
        }
    }
    if parts.is_empty() {
        return Err("fiction_empty_body");
    }
    Ok(FictionText {
        title,
        text: parts.join("\n\n"),
    })
}

#[cfg(test)]
#[path = "fiction/tests.rs"]
mod tests;
