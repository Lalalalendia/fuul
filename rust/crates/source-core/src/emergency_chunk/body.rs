//! Original process_body_tag: mask comments and script/style before
//! looking for real body boundaries. Keep original byte offsets.
use crate::book_text::trim;
use regex::{Captures, Regex};
use std::sync::OnceLock;

fn body_bounds(html: &str) -> Option<(usize, usize, usize, usize)> {
    static PATTERNS: OnceLock<(Regex, Regex, Regex, Regex)> = OnceLock::new();
    let (comments, hidden, open, close) = PATTERNS.get_or_init(|| {
        (
            Regex::new(r"(?s)<!--.*?-->").unwrap(),
            Regex::new(r"(?is)<script\b[^>]*>.*?</script\s*>|<style\b[^>]*>.*?</style\s*>")
                .unwrap(),
            Regex::new(r"(?i)<body(?:\s[^>]*)?>").unwrap(),
            Regex::new(r"(?i)</body\s*>").unwrap(),
        )
    });
    let blank = |m: &Captures<'_>| " ".repeat(m[0].len());
    let masked = comments.replace_all(html, blank);
    let masked = hidden.replace_all(&masked, blank);
    let open = open.find(&masked)?;
    let close = close.find_at(&masked, open.end())?;
    Some((open.start(), open.end(), close.start(), close.end()))
}

pub fn body_content(html: &str) -> String {
    body_bounds(html).map_or_else(
        || html.to_owned(),
        |(_, start, end, _)| trim(&html[start..end]).to_owned(),
    )
}

/// Original process_body_tag(..., body_content_only=False).
pub fn body_with_tags(html: &str) -> &str {
    body_bounds(html).map_or(html, |(start, _, _, end)| &html[start..end])
}

pub fn wrap(content: &str) -> String {
    let lower = trim(content).to_ascii_lowercase();
    let prefix = if lower.starts_with("<body") {
        ""
    } else {
        "<body>"
    };
    let suffix = if lower.ends_with("</body>") {
        ""
    } else {
        "</body>"
    };
    format!("{prefix}{content}{suffix}")
}

/// Replace one actual body, preserving the original byte-exact outer shell.
pub(crate) fn replace_body(original: &str, translated: &str) -> Option<String> {
    let (start, _, _, end) = body_bounds(original)?;
    let (target_start, _, _, target_end) = body_bounds(translated)?;
    let mut result = String::new();
    result.push_str(&original[..start]);
    result.push_str(&translated[target_start..target_end]);
    result.push_str(&original[end..]);
    Some(result)
}
