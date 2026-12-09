//! Original process_body_tag: mask comments and script/style before
//! looking for real body boundaries. Keep original byte offsets.
use crate::book_text::trim;
use regex::{Captures, Regex};
use std::sync::OnceLock;

pub fn body_content(html: &str) -> String {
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
    let Some(open) = open.find(&masked) else {
        return html.to_owned();
    };
    let Some(close) = close.find_at(&masked, open.end()) else {
        return html.to_owned();
    };
    trim(&html[open.end()..close.start()]).to_owned()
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
