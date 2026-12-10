//! Exact post identity and Editor.js text/title contracts.
use crate::book_text::{lf, trim, Result};
use regex::Regex;
use std::sync::OnceLock;

pub fn normalized_lines(text: &str) -> Vec<String> {
    let normalized = lf(text).replace(['\u{2028}', '\u{2029}'], "\n");
    let value = normalized.trim_matches('\n');
    if trim(value).is_empty() {
        Vec::new()
    } else {
        value.split('\n').map(str::to_owned).collect()
    }
}
fn signature(s: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    trim(
        &RE.get_or_init(|| Regex::new(r"[ \t\x{a0}]+").unwrap())
            .replace_all(s, " "),
    )
    .to_owned()
}
pub fn editor_lines_match(expected: &[String], actual: &[String]) -> bool {
    expected.len() == actual.len()
        && expected
            .iter()
            .zip(actual)
            .all(|(a, b)| signature(a) == signature(b))
}
fn suffix() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?s)^(.*?)(\s*\(\d+\))$").unwrap())
}
pub fn tag(title: &str) -> Result<String> {
    let value = trim(title);
    let name = suffix()
        .captures(value)
        .and_then(|m| m.get(1))
        .map_or(value, |m| trim(m.as_str()));
    if name.is_empty() {
        return Err("missing Boosty book tag".into());
    }
    Ok(name.to_owned())
}
fn prefix(s: &str, limit: usize) -> String {
    let mut used = 0;
    let mut result = String::new();
    for c in s.chars() {
        if used + c.len_utf16() > limit {
            break;
        }
        used += c.len_utf16();
        result.push(c);
    }
    result
}
pub fn fit_title(title: &str, limit: usize) -> Result<String> {
    let title = trim(title);
    if title.is_empty() || limit == 0 {
        return Err("invalid Boosty title/limit".into());
    }
    if title.encode_utf16().count() <= limit {
        return Ok(title.to_owned());
    }
    let captures = suffix().captures(title);
    let (name, suffix) = captures.as_ref().map_or((title, ""), |m| {
        (
            m.get(1).unwrap().as_str().trim_end(),
            m.get(2).unwrap().as_str(),
        )
    });
    let available = limit
        .checked_sub(suffix.encode_utf16().count())
        .filter(|n| *n > 0)
        .ok_or("part suffix does not fit")?;
    let mut ellipsis = if available >= 2 { "…" } else { "" };
    let mut name_prefix = prefix(name, available - ellipsis.len().min(1));
    if trim(&name_prefix).is_empty() {
        ellipsis = "";
        name_prefix = prefix(name, available);
    }
    if trim(&name_prefix).is_empty() {
        return Err("book title does not fit".into());
    }
    Ok(format!("{}{ellipsis}{suffix}", name_prefix.trim_end()))
}
pub fn canonical_url(raw: &str, slug: &str) -> Result<String> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let captures=RE.get_or_init(||Regex::new(r"(?i)^https://(?:www\.)?boosty\.to/([a-z0-9_-]+)/posts/([a-z0-9][a-z0-9-]{9,100})/?(?:[?#][^\s]*)?$").unwrap())
        .captures(trim(raw)).ok_or("invalid Boosty post permalink")?;
    if !slug.is_empty() && !captures[1].eq_ignore_ascii_case(slug) {
        return Err("Boosty post belongs to another creator".into());
    }
    Ok(format!(
        "https://boosty.to/{}/posts/{}",
        &captures[1], &captures[2]
    ))
}
