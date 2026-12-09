//! Source-only formatting used by the legacy Python HTML validator.
//! Explicit BRs are semantic boundaries; ordinary source newlines are not.
use crate::book_text::trim;
use regex::{Captures, Regex};
use std::sync::OnceLock;

const BR: &str = "\0BR_SPLIT\0";

struct Patterns {
    opaque: Regex,
    comments: Regex,
    br: Regex,
    newlines: Regex,
    block: Regex,
    starts_block: Regex,
    leaf: Regex,
    nested_leaf: Regex,
    tag: Regex,
    space: Regex,
    comma: Regex,
    dash: Regex,
    trailing: Regex,
}

fn patterns() -> &'static Patterns {
    static RE: OnceLock<Patterns> = OnceLock::new();
    RE.get_or_init(|| {
        let blocks = "p|div|h[1-6]|li|blockquote|table|tr|td|th|ul|ol|hr|body|html|section|article|nav|aside|header|footer";
        let leaves = "p|div|h[1-6]|li|blockquote|td|th";
        Patterns {
            opaque: Regex::new(r"(?is)<code\b[^>]*>.*?</code\s*>|<pre\b[^>]*>.*?</pre\s*>|<script\b[^>]*>.*?</script\s*>|<style\b[^>]*>.*?</style\s*>").unwrap(),
            comments: Regex::new(r"(?s)<!--.*?-->").unwrap(),
            br: Regex::new(r"(?i)<br\s*/?>").unwrap(),
            newlines: Regex::new(r"[\r\n]+").unwrap(),
            block: Regex::new(&format!(r"(?i)(</?(?:{blocks})\b[^>]*>)")).unwrap(),
            starts_block: Regex::new(&format!(r"(?i)^</?(?:{blocks})\b")).unwrap(),
            leaf: Regex::new(&format!(r"(?i)<({leaves})\b[^>]*>")).unwrap(),
            nested_leaf: Regex::new(&format!(r"(?i)<(?:{leaves})")).unwrap(),
            tag: Regex::new(r"<[^>]+>").unwrap(),
            space: Regex::new(r"\s+").unwrap(),
            comma: Regex::new(r"([,，])\s*</p>\s*<p[^>]*>").unwrap(),
            dash: Regex::new(r"\s*[—–−─-]+\s*</p>").unwrap(),
            trailing: Regex::new(r"(</(?:p|h1|div)>)").unwrap(),
        }
    })
}

fn mask(raw: &str) -> (String, Vec<(String, String)>) {
    let p = patterns();
    let mut regions = Vec::new();
    let masked = p.opaque.replace_all(trim(raw), |m: &Captures<'_>| {
        let region = if m[0].to_ascii_lowercase().starts_with("<code") {
            "inline"
        } else {
            "block"
        };
        let key = format!(
            "<opaque-html-{region} data-id=\"{}\"></opaque-html-{region}>",
            regions.len()
        );
        regions.push((key.clone(), m[0].to_owned()));
        key
    });
    let text = p.comments.replace_all(&masked, |m: &Captures<'_>| {
        let key = format!(
            "<opaque-html-comment data-id=\"{}\"></opaque-html-comment>",
            regions.len()
        );
        regions.push((key.clone(), m[0].to_owned()));
        key
    });
    (text.into_owned(), regions)
}

fn collapse(raw: &str) -> String {
    let p = patterns();
    let mut tags = Vec::new();
    let masked = p.tag.replace_all(raw, |m: &Captures<'_>| {
        let key = format!("\0WS_TAG_{}\0", tags.len());
        tags.push((key.clone(), m[0].to_owned()));
        key
    });
    let mut out = trim(&p.space.replace_all(&masked, " ")).to_owned();
    for (key, value) in tags {
        out = out.replace(&key, &value);
    }
    out
}

fn continues(text: &str) -> bool {
    trim(text)
        .chars()
        .next_back()
        .is_some_and(char::is_alphabetic)
}

fn begins_lower(text: &str) -> bool {
    text.chars()
        .find(|c| c.is_alphabetic())
        .is_some_and(char::is_lowercase)
}

fn leaf(open: &str, tag: &str, inner: &str, close: &str) -> String {
    if !inner.contains(BR) {
        return format!("{open}{}{close}", collapse(inner));
    }
    let parts = inner
        .split(BR)
        .filter(|s| !trim(s).is_empty())
        .map(collapse)
        .collect::<Vec<_>>();
    if parts.is_empty() {
        return format!("{open}{inner}{close}");
    }
    let nested = matches!(
        tag,
        "div" | "blockquote" | "li" | "section" | "article" | "td" | "th"
    );
    let mut result = Vec::new();
    for (i, mut part) in parts.iter().cloned().enumerate() {
        if i > 0 && begins_lower(&part) && !part.starts_with('…') {
            part.insert(0, '…');
        }
        if i + 1 < parts.len() && continues(&part) {
            part.push('…');
        }
        result.push(if nested {
            format!("<p>{part}</p>")
        } else {
            format!("{open}{part}{close}")
        });
    }
    if nested {
        format!("{open}\n{}\n{close}", result.join("\n"))
    } else {
        result.join("\n")
    }
}

fn split_leaves(raw: &str) -> String {
    let p = patterns();
    let lower = raw.to_ascii_lowercase();
    let mut out = String::new();
    let mut cursor = 0;
    for m in p.leaf.captures_iter(raw) {
        let opening = m.get(0).expect("entire match");
        if opening.start() < cursor {
            continue;
        }
        let tag = m[1].to_ascii_lowercase();
        let close = format!("</{tag}>");
        let Some(offset) = lower[opening.end()..].find(&close) else {
            continue;
        };
        let end = opening.end() + offset;
        let inner = &raw[opening.end()..end];
        if p.nested_leaf.is_match(inner) {
            continue;
        }
        out.push_str(&raw[cursor..opening.start()]);
        cursor = end + close.len();
        out.push_str(&leaf(opening.as_str(), &tag, inner, &raw[end..cursor]));
    }
    out.push_str(&raw[cursor..]);
    out
}

fn wrap_lines(raw: &str, regions: &[(String, String)]) -> String {
    let p = patterns();
    let lines = raw
        .lines()
        .map(trim)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>();
    let mut out = Vec::new();
    for (i, line) in lines.iter().enumerate() {
        let opaque = regions.iter().any(|(key, _)| {
            (key.starts_with("<opaque-html-block") || key.starts_with("<opaque-html-comment"))
                && key == *line
        });
        if p.starts_block.is_match(line) || opaque {
            out.push((*line).to_owned());
            continue;
        }
        let mut line = (*line).to_owned();
        if i == 0 && begins_lower(&line) {
            line.insert(0, '…');
        }
        if i + 1 == lines.len() && continues(&line) {
            line.push('…');
        }
        out.push(format!("<p>{line}</p>"));
    }
    out.join("\n")
}

pub(super) fn normalize(raw: &str) -> String {
    let p = patterns();
    let (masked, regions) = mask(raw);
    let text = p.br.replace_all(&masked, BR);
    let text = p.newlines.replace_all(&text, " ");
    let text = p.block.replace_all(&text, "\n$1\n");
    let split = split_leaves(&text).replace(BR, "\n");
    let text = wrap_lines(&split, &regions);
    let text = p.comma.replace_all(&text, "$1 ");
    let text = p.dash.replace_all(&text, "…</p>");
    let text = p.trailing.replace_all(&text, "$1\n");
    let mut text = text
        .lines()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join("\n");
    for (key, value) in regions {
        text = text.replace(&key, &value);
    }
    text
}
