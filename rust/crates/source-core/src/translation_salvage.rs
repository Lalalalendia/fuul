//! Source-aware presentation cleanup. Never invent translated words or accept
//! model-owned internal markers that cannot be attributed to the source.
use crate::{book_text::trim, source_snapshot::unescape};
use regex::{Captures, Regex};
use std::{collections::HashMap, sync::OnceLock};
const BLOCK_TAGS: &[&str] = &[
    "address",
    "article",
    "aside",
    "blockquote",
    "br",
    "dd",
    "div",
    "dl",
    "dt",
    "figcaption",
    "figure",
    "footer",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "tr",
    "ul",
];
struct Patterns {
    tag: Regex,
    parts: Regex,
    entity: Regex,
    marker: Regex,
    image: Regex,
    link: Regex,
    fence: Regex,
    code: Regex,
    bold: Regex,
    underscore: Regex,
    strike: Regex,
    heading: Regex,
    spaces: Regex,
    nl_space: Regex,
    nls: Regex,
}
fn p() -> &'static Patterns {
    static P: OnceLock<Patterns> = OnceLock::new();
    fn re(s: &str) -> Regex {
        Regex::new(s).expect("constant pattern")
    }
    P.get_or_init(|| Patterns {
        tag: re(r"(?is)<\s*/?\s*[a-z][a-z0-9:_-]*[^>]*>"),
        parts: re(r"(?is)^<\s*(/?)\s*([a-z][a-z0-9:_-]*)[^>]*>$"),
        entity: re(r"(?is)&(?:nbsp|amp|lt|gt|quot|apos|#\d+|#[xX][0-9a-fA-F]+);"),
        marker: re(r"(?i)\b(?:TSEG|TSRC)_\d{3,}\b|⟦[^⟧]{1,80}⟧"),
        image: re(r"!\[[^\]]*\]\([^\)]+\)"),
        link: re(r"\[([^\]]+)\]\([^\)]+\)"),
        fence: re(r"(?m)^\s*(?:\x60\x60\x60|~~~)(?:[^\n]*)?$"),
        code: re(r"\x60([^\x60\n]+)\x60"),
        bold: re(r"(?s)\*\*(.+?)\*\*"),
        underscore: re(r"(?s)__(.+?)__"),
        strike: re(r"(?s)~~(.+?)~~"),
        heading: re(r"(?m)^\s*#{1,6}\s+"),
        spaces: re(r"[ \t]{2,}"),
        nl_space: re(r"[ \t]*\n[ \t]*"),
        nls: re(r"\n{3,}"),
    })
}
fn tag_key(token: &str) -> String {
    p().parts
        .captures(token)
        .map(|m| format!("<{}{}>", &m[1], m[2].to_lowercase()))
        .unwrap_or_default()
}
fn budget(re: &Regex, text: &str, key: impl Fn(&str) -> String) -> HashMap<String, usize> {
    let mut out = HashMap::new();
    for m in re.find_iter(text) {
        *out.entry(key(m.as_str())).or_insert(0) += 1;
    }
    out
}
fn consume(b: &mut HashMap<String, usize>, key: &str) -> bool {
    if let Some(n) = b.get_mut(key) {
        if *n > 0 {
            *n -= 1;
            return true;
        }
    }
    false
}
pub fn leaks(text: &str, source: &str) -> Vec<String> {
    let p = p();
    let mut tags = budget(&p.tag, source, tag_key);
    let mut markers = budget(&p.marker, source, str::to_owned);
    let mut out = Vec::new();
    for m in p.tag.find_iter(text) {
        if !consume(&mut tags, &tag_key(m.as_str())) {
            out.push(m.as_str().into());
        }
    }
    for m in p.marker.find_iter(text) {
        if !consume(&mut markers, m.as_str()) {
            out.push(m.as_str().into());
        }
    }
    out
}
// Equivalent to (?<!X)X([^X\n]+?)X(?!X), avoiding lookaround dependencies.
// ASCII delimiter boundaries use bytes; the untouched payload stays UTF-8.
fn single_emphasis(text: &str, mark: u8) -> String {
    let b = text.as_bytes();
    let mut out = String::new();
    let (mut i, mut last) = (0, 0);
    while i < b.len() {
        if b[i] != mark || (i > 0 && b[i - 1] == mark) {
            i += 1;
            continue;
        }
        let start = i + 1;
        let mut end = start;
        while end < b.len() && b[end] != mark && b[end] != b'\n' {
            end += 1;
        }
        if end > start
            && end < b.len()
            && b[end] == mark
            && (end + 1 == b.len() || b[end + 1] != mark)
        {
            out.push_str(&text[last..i]);
            out.push_str(&text[start..end]);
            last = end + 1;
            i = last;
        } else {
            i += 1;
        }
    }
    out.push_str(&text[last..]);
    out
}
#[derive(Debug, Clone)]
pub struct Salvage {
    pub text: String,
    pub changed: bool,
    pub safe: bool,
    pub reasons: Vec<&'static str>,
    pub removed_markup_count: usize,
    pub decoded_entity_count: usize,
}
impl Salvage {
    pub fn json(&self) -> serde_json::Value {
        serde_json::json!({"text":self.text,"changed":self.changed,"safe":self.safe,"reasons":self.reasons,"removed_markup_count":self.removed_markup_count,"decoded_entity_count":self.decoded_entity_count})
    }
}
pub fn salvage(original: &str, source: &str) -> Salvage {
    let p = p();
    let mut reasons = Vec::new();
    let (mut current, removed, decoded) = clean_html(original, source, &mut reasons);
    current = clean_markdown(current, source, &mut reasons);
    let normalized = current
        .replace('\u{a0}', " ")
        .replace(['\u{200b}', '\u{feff}'], "");
    let normalized = p.nl_space.replace_all(&normalized, "\n");
    let normalized = p.nls.replace_all(&normalized, "\n\n");
    let normalized = p.spaces.replace_all(&normalized, " ");
    let normalized = trim(&normalized).to_owned();
    if normalized != current {
        reasons.push("whitespace");
    }
    current = normalized;
    let mut safe = leaks(&current, source).is_empty();
    if !safe {
        reasons.push("markup_leak");
    }
    if !trim(source).is_empty() && trim(&current).is_empty() {
        safe = false;
        reasons.push("empty_after_salvage");
    }
    Salvage {
        changed: current != original,
        text: current,
        safe,
        reasons,
        removed_markup_count: removed,
        decoded_entity_count: decoded,
    }
}

fn clean_html(
    original: &str,
    source: &str,
    reasons: &mut Vec<&'static str>,
) -> (String, usize, usize) {
    let p = p();
    let mut tags = budget(&p.tag, source, tag_key);
    let mut removed = 0usize;
    let mut current = p
        .tag
        .replace_all(original, |c: &Captures| {
            let token = &c[0];
            if consume(&mut tags, &tag_key(token)) {
                return token.to_owned();
            }
            removed += 1;
            let name = p
                .parts
                .captures(token)
                .map(|m| m[2].to_lowercase())
                .unwrap_or_default();
            if BLOCK_TAGS.contains(&name.as_str()) {
                "\n".into()
            } else {
                String::new()
            }
        })
        .into_owned();
    if removed > 0 {
        reasons.push("html_markup");
    }
    let mut entities = budget(&p.entity, source, str::to_lowercase);
    let mut decoded = 0;
    current = p
        .entity
        .replace_all(&current, |c: &Captures| {
            let token = &c[0];
            if consume(&mut entities, &token.to_lowercase()) {
                return token.to_owned();
            }
            let value = unescape(token);
            if value != token {
                decoded += 1;
            }
            value
        })
        .into_owned();
    if decoded > 0 {
        reasons.push("html_entity");
    }
    (current, removed, decoded)
}

fn clean_markdown(mut current: String, source: &str, reasons: &mut Vec<&'static str>) -> String {
    let p = p();
    let before = current.clone();
    if !source.contains("![") {
        current = p.image.replace_all(&current, "").into_owned();
    }
    if !source.contains("](") {
        current = p.link.replace_all(&current, "$1").into_owned();
    }
    if !source.contains("\x60\x60\x60") && !source.contains("~~~") {
        current = p.fence.replace_all(&current, "").into_owned();
    }
    if !source.contains('\x60') {
        current = p.code.replace_all(&current, "$1").into_owned();
    }
    if !source.contains("**") {
        current = p.bold.replace_all(&current, "$1").into_owned();
    }
    if !source.contains("__") {
        current = p.underscore.replace_all(&current, "$1").into_owned();
    }
    if !source.contains("~~") {
        current = p.strike.replace_all(&current, "$1").into_owned();
    }
    if !source.contains('*') {
        current = single_emphasis(&current, b'*');
    }
    if !source.contains('_') {
        current = single_emphasis(&current, b'_');
    }
    if !p.heading.is_match(source) {
        current = p.heading.replace_all(&current, "").into_owned();
    }
    if current != before {
        reasons.push("markdown");
    }
    current
}
