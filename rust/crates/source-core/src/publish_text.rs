//! Pure translation publication preparation. No remote writes.
//! HTML tokenizer plus a small fragment tree for original heading/body contracts.
//! No browser repair or sanitizer; callers must retain existing publish policies.
use crate::{
    book_text::{lf, trim, Result},
    chapter_numbers::{
        clean_title_shell, extract_chapter_number_smart, parse_digits, russian_prefix_span,
    },
    html_dom::{name, Fragment},
    ready_translation::text_to_html,
    txt_structure::lines,
};
pub mod reupload;

use regex::Regex;
use serde_json::{json, Value};
use std::sync::OnceLock;
use unicode_normalization::UnicodeNormalization;

pub fn normalize_title(value: &str, expected: Option<i64>) -> Result<String> {
    static START: OnceLock<Regex> = OnceLock::new();
    static DIGIT: OnceLock<Regex> = OnceLock::new();
    let s = clean_title_shell(value);
    let Some(m) = START
        .get_or_init(|| Regex::new(r"(?i)^\s*(?:глава|chapter|ch)\b\s*(.*)$").unwrap())
        .captures(&s)
    else {
        return Ok(s);
    };
    let rest = m.get(1).unwrap().as_str();
    let (found, end) = if let Some(d) = DIGIT
        .get_or_init(|| Regex::new(r"^\s*[._\-№#]*0*(\d+)\b").unwrap())
        .captures(rest)
    {
        (
            Some(parse_digits(d.get(1).unwrap().as_str())?),
            d.get(0).unwrap().end(),
        )
    } else {
        russian_prefix_span(rest)?
    };
    let Some(found) = found else {
        return Ok(s);
    };
    let number = expected.filter(|n| *n > 0).unwrap_or(found);
    let tail = trim(rest[end..].trim_start_matches(|c: char| {
        c.is_whitespace() || matches!(c, '.' | ':' | '：' | '-' | '—' | '–')
    }));
    Ok(if tail.is_empty() {
        format!("Глава {number}")
    } else {
        format!("Глава {number}. {tail}")
    })
}
const HEADINGS: &[&str] = &["h1", "h2", "h3", "h4", "h5", "h6"];
pub fn extract_title_body(index: i64, html: &str, plain: &str) -> Result<(String, String)> {
    if !trim(html).is_empty() {
        let mut f = Fragment::new(html);
        let root = f.root();
        if let Some(h) = f.first(root, HEADINGS) {
            let title = f.text(h, " ");
            if !title.is_empty() {
                f.nodes[h].removed = true;
                let body = f.body(root);
                return Ok((
                    title,
                    if body.is_empty() {
                        text_to_html(plain)
                    } else {
                        body
                    },
                ));
            }
        }
        if let Some(p) = f.first(root, &["p"]) {
            let title = f.text(p, " ");
            if extract_chapter_number_smart(&title)?.is_some() {
                f.nodes[p].removed = true;
                let body = f.body(root);
                return Ok((
                    title,
                    if body.is_empty() {
                        text_to_html(plain)
                    } else {
                        body
                    },
                ));
            }
        }
    }
    let ls = lines(plain)
        .into_iter()
        .map(trim)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>();
    if let Some(first) = ls.first() {
        if extract_chapter_number_smart(first)?.is_some() {
            return Ok((first.to_string(), text_to_html(&ls[1..].join("\n"))));
        }
    }
    Ok((
        format!("Глава {index}"),
        if trim(html).is_empty() {
            text_to_html(plain)
        } else {
            trim(html).to_owned()
        },
    ))
}
fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
pub fn prepare(row: &Value) -> Result<Value> {
    let index = row["chapter_index"].as_i64().unwrap_or(0);
    let plain = field(row, "translated_text");
    let (title, html) = extract_title_body(index, field(row, "translated_html"), plain)?;
    let title = normalize_title(
        &title,
        extract_chapter_number_smart(field(row, "chapter_title"))?,
    )?;
    Ok(
        json!({"num":index,"title":title,"text":plain,"html":html,"rulate_chapter_id":row["rulate_chapter_id"].as_i64().unwrap_or(0).max(0)}),
    )
}
fn title_key(s: &str) -> String {
    s.nfkc()
        .flat_map(char::to_lowercase)
        .map(|c| if c == 'ё' { 'е' } else { c })
        .filter(|c| c.is_alphanumeric())
        .collect()
}
pub fn remove_duplicate(html: &str) -> (String, String, bool) {
    if trim(html).is_empty() {
        return (html.to_owned(), String::new(), false);
    }
    let mut f = Fragment::new(html);
    let root = f.root();
    if let Some(h) = f.first(root, HEADINGS) {
        let key = title_key(&f.text(h, " "));
        if !key.is_empty() {
            let candidate = (h + 1..f.nodes.len()).find(|&id| {
                matches!(
                    name(&f.nodes[id].kind),
                    "p" | "h1" | "h2" | "h3" | "h4" | "h5" | "h6" | "li" | "blockquote"
                ) && !f.in_tree(id, h)
                    && !f.text(id, " ").is_empty()
            });
            if let Some(c) = candidate {
                if title_key(&f.text(c, " ")) == key {
                    f.nodes[c].removed = true;
                    return (f.html(), f.text(root, "\n"), true);
                }
            }
        }
    }
    (html.to_owned(), f.text(root, "\n"), false)
}
pub fn strip_leading_title(plain: &str, title: &str) -> String {
    let normalized = lf(plain);
    let canonical = |s: &str| {
        s.nfkc()
            .flat_map(char::to_lowercase)
            .collect::<String>()
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
    };
    let target = canonical(title);
    if target.is_empty() {
        return normalized;
    }
    let mut lines = normalized.split('\n').collect::<Vec<_>>();
    if let Some(i) = lines.iter().position(|s| !trim(s).is_empty()) {
        if canonical(lines[i]) == target {
            lines.remove(i);
        }
    }
    trim(&lines.join("\n")).to_owned()
}

/// Original monotonic publishing schedule; late first attempts start immediately.
pub fn spread_publish_deadline(
    started: f64,
    slot: usize,
    total: usize,
    duration: f64,
) -> Result<f64> {
    if !started.is_finite()
        || !duration.is_finite()
        || duration < 0.0
        || total == 0
        || slot >= total
    {
        return Err("invalid publication schedule".into());
    }
    let deadline = started + duration * slot as f64 / total as f64;
    if !deadline.is_finite() {
        return Err("publication deadline overflow".into());
    }
    Ok(deadline)
}

/// The source database bridge stores visible body text, not the document head.
pub fn translated_body_text(html: &str) -> String {
    let fragment = Fragment::new(html);
    let root = fragment.root();
    fragment.text(fragment.first(root, &["body"]).unwrap_or(root), "\n")
}
