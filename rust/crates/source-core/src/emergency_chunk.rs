//! Original EmergencyTask string split and ChunkAssembler body extraction.
//! These are the legacy raw chunks, NOT the DOM-safe split_v2 planner.
use crate::{
    book_text::{trim, Result},
    publication_gate,
};
use regex::Regex;
use std::sync::OnceLock;

mod body;
pub(crate) use body::replace_body;
pub use body::{body_content, body_with_tags, wrap};

#[derive(Debug, PartialEq, Eq)]
pub struct Parts {
    pub prefix: String,
    pub chunks: Vec<String>,
    pub suffix: String,
}

fn bounds(raw: &str) -> (&str, &str, &str) {
    // ASCII tag matching keeps original UTF-8 byte offsets.
    let lower = raw.to_ascii_lowercase();
    if let (Some(open), Some(close)) = (lower.find("<body"), lower.rfind("</body>")) {
        let start = lower[open..].find('>').map_or(0, |i| open + i + 1);
        if start <= close {
            return (&raw[..start], &raw[start..close], &raw[close..]);
        }
    }
    ("", raw, "")
}

fn byte_at(text: &str, offset: usize) -> usize {
    text.char_indices()
        .nth(offset)
        .map_or(text.len(), |(i, _)| i)
}

fn best(text: &str) -> Option<usize> {
    static PATTERNS: OnceLock<[Regex; 4]> = OnceLock::new();
    if let Some(i) = text.rfind("</p>") {
        return Some(i + 4);
    }
    let patterns = PATTERNS.get_or_init(|| {
        [
            Regex::new(r"(?i)(<br\s*/?>\s*){2,}").unwrap(),
            Regex::new(r"(?i)</(div|h[1-6]|blockquote)>").unwrap(),
            Regex::new(r"(?i)<br\s*/?>").unwrap(),
            Regex::new(r"[.!?]\s+").unwrap(),
        ]
    });
    for pattern in patterns {
        if let Some(found) = pattern.find_iter(text).last() {
            return Some(found.end());
        }
    }
    text.rfind(' ').map(|i| i + 1)
}

pub fn split(raw: &str) -> Parts {
    let (prefix, content, suffix) = bounds(raw);
    let len = content.chars().count();
    let mid = len / 2;
    let midpoint = byte_at(content, mid);
    let cut = if len < 500 {
        midpoint
    } else {
        // Original int(50 + text_len * 0.1); the integral result is
        // identical for the bounded EPUB member sizes.
        let radius = 50 + len / 10;
        let start = byte_at(content, mid.saturating_sub(radius));
        let end = byte_at(content, mid.saturating_add(radius).min(len));
        best(&content[start..end]).map_or(midpoint, |offset| start + offset)
    };
    Parts {
        prefix: prefix.to_owned(),
        chunks: vec![content[..cut].to_owned(), content[cut..].to_owned()],
        suffix: suffix.to_owned(),
    }
}

/// EmergencyTask refuses empty/whitespace-only halves.
pub fn plan(raw: &str) -> Result<Parts> {
    let parts = split(raw);
    if parts.chunks.iter().any(|chunk| trim(chunk).is_empty()) {
        return Err("emergency split did not produce two nonempty parts".into());
    }
    Ok(parts)
}

/// Caller supplies source and translated chunks in exact index order.
/// Reconstruct and compare the actual original before local publication.
pub fn assemble(
    original: &str,
    chapter: &str,
    prefix: &str,
    suffix: &str,
    chunks: &[&str],
    translated: &[&str],
) -> Result<String> {
    if chunks.len() < 2
        || chunks.len() != translated.len()
        || chunks.iter().any(|chunk| trim(chunk).is_empty())
        || translated
            .iter()
            .any(|chunk| trim(&body_content(chunk)).is_empty())
    {
        return Err("incomplete emergency chunk set".into());
    }
    if format!("{prefix}{}{suffix}", chunks.concat()) != original {
        return Err("emergency chunk source does not reconstruct original".into());
    }
    let content = translated
        .iter()
        .map(|chunk| body_content(chunk))
        .collect::<String>();
    publication_gate::finalize(original, &format!("{prefix}{content}{suffix}"), chapter)
}

#[cfg(test)]
mod tests {
    use super::{assemble, body_content, plan, split, wrap};

    #[test]
    fn original_short_unicode_midpoint_and_long_boundary() {
        let parts = split("<html><BODY class='x'>甲😀乙丙</BODY></html>");
        assert_eq!(parts.chunks, ["甲😀", "乙丙"]);
        assert_eq!(parts.prefix, "<html><BODY class='x'>");
        assert_eq!(parts.suffix, "</BODY></html>");
        let long = format!(
            "<body><p>{}</p><p>{}</p></body>",
            "甲".repeat(300),
            "乙".repeat(300)
        );
        let parts = plan(&long).unwrap();
        assert!(parts.chunks[0].ends_with("</p>"));
        assert_eq!(
            format!("{}{}{}", parts.prefix, parts.chunks.concat(), parts.suffix),
            long
        );
        assert!(plan("甲").is_err());
    }

    #[test]
    fn body_extraction_and_strict_source_reconstruction() {
        assert_eq!(body_content("<!-- <body>fake</body> --><script>'<body>fake</body>'</script><BODY id='x'>  А  </BODY>"),"А");
        assert_eq!(wrap("<p>甲</p>"), "<body><p>甲</p></body>");
        let html = assemble(
            "<body>甲乙</body>",
            "one.xhtml",
            "<body>",
            "</body>",
            &["甲", "乙"],
            &["<body>А</body>", "<body>Б</body>"],
        )
        .unwrap();
        assert_eq!(body_content(&html), "АБ");
        assert!(assemble(
            "<body>甲乙</body>",
            "one.xhtml",
            "<body>",
            "</body>",
            &["乙", "甲"],
            &["А", "Б"]
        )
        .is_err());
    }
}
