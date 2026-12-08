//! Pure translation publication preparation. No remote writes.
//! HTML tokenizer plus a small fragment tree for original heading/body contracts.
//! No browser repair or sanitizer; callers must retain existing publish policies.
use crate::{
    book_text::{lf, trim, Result},
    chapter_numbers::{
        clean_title_shell, extract_chapter_number_smart, parse_digits, russian_prefix_span,
    },
    ready_translation::text_to_html,
    txt_structure::lines,
};
use html5gum::{DefaultEmitter, Token, Tokenizer};
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::BTreeMap, sync::OnceLock};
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
#[derive(Debug)]
enum Kind {
    Root,
    Tag(String, BTreeMap<String, String>, bool),
    Text(String),
    Comment(String),
    Doctype(String),
}
#[derive(Debug)]
struct Node {
    kind: Kind,
    parent: Option<usize>,
    children: Vec<usize>,
    removed: bool,
}
struct Fragment {
    nodes: Vec<Node>,
}
fn name(kind: &Kind) -> &str {
    if let Kind::Tag(n, _, _) = kind {
        n
    } else {
        ""
    }
}
fn void(n: &str) -> bool {
    matches!(
        n,
        "area"
            | "base"
            | "br"
            | "col"
            | "embed"
            | "hr"
            | "img"
            | "input"
            | "link"
            | "meta"
            | "param"
            | "source"
            | "track"
            | "wbr"
    )
}
fn escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}
fn attribute(s: &str) -> String {
    let s = escape(s);
    if s.contains('"') && !s.contains('\'') {
        format!("'{s}'")
    } else {
        format!("\"{}\"", s.replace('"', "&quot;"))
    }
}
impl Fragment {
    fn new(raw: &str) -> Self {
        Self::parse(raw, false)
    }
    // Python html.parser treats literal comments inside <title> as nodes;
    // HTML5 tokenization instead returns RCDATA. Recover only source-owned
    // marker comments in the render path, without changing ordinary parsing.
    fn parse(raw: &str, marked: bool) -> Self {
        let mut f = Self {
            nodes: vec![Node {
                kind: Kind::Root,
                parent: None,
                children: Vec::new(),
                removed: false,
            }],
        };
        let mut stack = vec![0];
        let mut emitter = DefaultEmitter::default();
        emitter.naively_switch_states(true);
        for t in Tokenizer::new_with_emitter(raw, emitter).flatten() {
            let parent = *stack.last().unwrap();
            match t {
                Token::StartTag(t) => {
                    let n = String::from_utf8_lossy(&t.name).into_owned();
                    let empty = void(&n);
                    let self_closing = t.self_closing;
                    let attrs = t
                        .attributes
                        .into_iter()
                        .map(|(k, v)| {
                            let key = String::from_utf8_lossy(&k).into_owned();
                            let mut value = String::from_utf8_lossy(&v).into_owned();
                            if matches!(
                                key.as_str(),
                                "class"
                                    | "rel"
                                    | "rev"
                                    | "headers"
                                    | "accept-charset"
                                    | "accesskey"
                                    | "sandbox"
                            ) {
                                value = value.split_whitespace().collect::<Vec<_>>().join(" ");
                            }
                            (key, value)
                        })
                        .collect();
                    let id = f.push(parent, Kind::Tag(n, attrs, empty));
                    if !empty && !self_closing {
                        stack.push(id);
                    }
                }
                Token::EndTag(t) => {
                    let n = String::from_utf8_lossy(&t.name);
                    if let Some(i) = stack
                        .iter()
                        .rposition(|id| name(&f.nodes[*id].kind) == n.as_ref())
                    {
                        if i > 0 {
                            stack.truncate(i);
                        }
                    }
                }
                Token::String(s) => {
                    let mut s = String::from_utf8_lossy(&s).into_owned();
                    if !s.is_empty()
                        && s.chars()
                            .all(|c| matches!(c, ' ' | '\t' | '\n' | '\r' | '\u{c}'))
                        && !stack
                            .iter()
                            .any(|id| matches!(name(&f.nodes[*id].kind), "pre" | "textarea"))
                    {
                        s = if s.contains('\n') {
                            "\n".into()
                        } else {
                            " ".into()
                        };
                    }
                    if marked && name(&f.nodes[parent].kind) == "title" {
                        static TITLE_MARKERS: OnceLock<Regex> = OnceLock::new();
                        let re = TITLE_MARKERS.get_or_init(|| {
                            Regex::new(r"<!--(\s*(?:TSEG_\d{6}|TSRC_[0-9a-fA-F]{12})\s*)-->")
                                .unwrap()
                        });
                        let mut last = 0;
                        for m in re.captures_iter(&s) {
                            let full = m.get(0).unwrap();
                            if !raw.contains(full.as_str()) {
                                continue;
                            }
                            if full.start() > last {
                                f.push(parent, Kind::Text(s[last..full.start()].to_owned()));
                            }
                            f.push(parent, Kind::Comment(m[1].to_owned()));
                            last = full.end();
                        }
                        if last < s.len() {
                            f.push(parent, Kind::Text(s[last..].to_owned()));
                        }
                    } else if !s.is_empty() {
                        f.push(parent, Kind::Text(s));
                    }
                }
                Token::Comment(s) => {
                    f.push(
                        parent,
                        Kind::Comment(String::from_utf8_lossy(&s).into_owned()),
                    );
                }
                Token::Doctype(d) => {
                    f.push(
                        parent,
                        Kind::Doctype(String::from_utf8_lossy(&d.name).into_owned()),
                    );
                }
                _ => {}
            }
        }
        f
    }
    fn push(&mut self, parent: usize, kind: Kind) -> usize {
        let i = self.nodes.len();
        self.nodes.push(Node {
            kind,
            parent: Some(parent),
            children: Vec::new(),
            removed: false,
        });
        self.nodes[parent].children.push(i);
        i
    }
    fn in_tree(&self, id: usize, root: usize) -> bool {
        let mut current = Some(id);
        while let Some(i) = current {
            if self.nodes[i].removed {
                return false;
            }
            if i == root {
                return true;
            }
            current = self.nodes[i].parent;
        }
        false
    }
    fn first(&self, root: usize, names: &[&str]) -> Option<usize> {
        (root + 1..self.nodes.len())
            .find(|&id| names.contains(&name(&self.nodes[id].kind)) && self.in_tree(id, root))
    }
    fn root(&self) -> usize {
        self.first(0, &["body"]).unwrap_or(0)
    }
    fn strings(&self, root: usize, out: &mut Vec<String>) {
        let node = &self.nodes[root];
        if node.removed {
            return;
        }
        match &node.kind {
            Kind::Text(s) => {
                let s = trim(s);
                if !s.is_empty() {
                    out.push(s.to_owned());
                }
            }
            Kind::Tag(n, _, _)
                if matches!(n.as_str(), "script" | "style" | "template" | "rt" | "rp") => {}
            Kind::Root | Kind::Tag(_, _, _) => {
                for &child in &node.children {
                    self.strings(child, out);
                }
            }
            _ => {}
        }
    }
    fn text(&self, root: usize, sep: &str) -> String {
        let mut out = Vec::new();
        self.strings(root, &mut out);
        out.join(sep)
    }
    fn render(&self, id: usize, out: &mut String, raw: bool) {
        let node = &self.nodes[id];
        if node.removed {
            return;
        }
        match &node.kind {
            Kind::Root => {
                for &c in &node.children {
                    self.render(c, out, false);
                }
            }
            Kind::Text(s) => {
                if raw {
                    out.push_str(s);
                } else {
                    out.push_str(&escape(s));
                }
            }
            Kind::Comment(s) => out.push_str(&format!("<!--{s}-->")),
            Kind::Doctype(s) => out.push_str(&format!("<!DOCTYPE {s}>\n")),
            Kind::Tag(n, attrs, empty) => {
                out.push('<');
                out.push_str(n);
                for (k, v) in attrs {
                    out.push(' ');
                    out.push_str(k);
                    out.push('=');
                    out.push_str(&attribute(v));
                }
                if *empty {
                    out.push_str("/>");
                    return;
                }
                out.push('>');
                for &c in &node.children {
                    self.render(c, out, matches!(n.as_str(), "script" | "style"));
                }
                out.push_str("</");
                out.push_str(n);
                out.push('>');
            }
        }
    }
    fn body(&self, root: usize) -> String {
        let mut out = String::new();
        // BeautifulSoup's original publisher joins str(node) for direct children:
        // Comment/Doctype are NavigableString here, while nested comments retain markup.
        for &id in &self.nodes[root].children {
            if self.nodes[id].removed {
                continue;
            }
            match &self.nodes[id].kind {
                Kind::Comment(s) | Kind::Doctype(s) => out.push_str(s),
                _ => self.render(id, &mut out, false),
            }
        }
        trim(&out).to_owned()
    }
    fn html(&self) -> String {
        let mut out = String::new();
        self.render(0, &mut out, false);
        out
    }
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

// Shared parsed fragment: immutable text slots for source/target preparation.
#[derive(Clone, Debug)]
pub(crate) struct DomSlot {
    pub id: usize,
    pub text: String,
    pub parent: String,
    pub path: String,
    pub tag_path: Vec<usize>,
    pub ordinal: usize,
}
fn tag_name(kind: &Kind) -> &str {
    match kind {
        Kind::Root => "[document]",
        Kind::Tag(n, _, _) => n,
        _ => "",
    }
}
fn raw_slot(kind: &Kind) -> Option<&str> {
    match kind {
        Kind::Text(s) | Kind::Doctype(s) => Some(s),
        _ => None,
    }
}
impl Fragment {
    fn visible_slots(&self, root: usize) -> Vec<DomSlot> {
        let mut out = Vec::new();
        for (id, node) in self.nodes.iter().enumerate() {
            let Some(text) = raw_slot(&node.kind) else {
                continue;
            };
            if trim(text).is_empty() || !self.in_tree(id, root) {
                continue;
            }
            let Some(parent) = node.parent else {
                continue;
            };
            let mut cursor = parent;
            let mut hidden = false;
            let mut tags = Vec::new();
            let mut names = Vec::new();
            while cursor != root {
                if matches!(tag_name(&self.nodes[cursor].kind), "script" | "style") {
                    hidden = true;
                    break;
                }
                let Some(ancestor) = self.nodes[cursor].parent else {
                    hidden = true;
                    break;
                };
                let index = self.nodes[ancestor]
                    .children
                    .iter()
                    .filter(|&&c| matches!(self.nodes[c].kind, Kind::Tag(..)))
                    .position(|&c| c == cursor)
                    .unwrap_or(0);
                tags.push(index);
                names.push(format!("{}[{index}]", tag_name(&self.nodes[cursor].kind)));
                cursor = ancestor;
            }
            if hidden || matches!(tag_name(&self.nodes[root].kind), "script" | "style") {
                continue;
            }
            tags.reverse();
            names.push(tag_name(&self.nodes[root].kind).to_owned());
            names.reverse();
            let siblings = &self.nodes[parent].children;
            let raw_ordinal = siblings
                .iter()
                .take_while(|&&c| c != id)
                .filter(|&&c| raw_slot(&self.nodes[c].kind).is_some())
                .count();
            let ordinal = siblings
                .iter()
                .take_while(|&&c| c != id)
                .filter(|&&c| raw_slot(&self.nodes[c].kind).is_some_and(|s| !trim(s).is_empty()))
                .count();
            out.push(DomSlot {
                id,
                text: text.to_owned(),
                parent: tag_name(&self.nodes[parent].kind).to_owned(),
                path: format!("/{}/text()[{raw_ordinal}]", names.join("/")),
                tag_path: tags,
                ordinal,
            });
        }
        out
    }
}
pub(crate) fn snapshot_dom(raw: &str) -> (String, Vec<DomSlot>) {
    let f = Fragment::new(raw);
    let root = f.root();
    let title = f
        .first(0, &["title"])
        .map(|id| f.text(id, " "))
        .filter(|s| !s.is_empty())
        .or_else(|| f.first(root, &["h1", "h2", "h3"]).map(|id| f.text(id, " ")))
        .unwrap_or_default();
    (title, f.visible_slots(root))
}
pub(crate) fn strip_source_slots(
    raw: &str,
    decisions: &[serde_json::Value],
) -> (String, Vec<serde_json::Value>) {
    let mut f = Fragment::new(raw);
    let slots = f.visible_slots(f.root());
    let mut removed = Vec::new();
    if slots.len() != decisions.len() {
        return (raw.to_owned(), removed);
    }
    let excluded: std::collections::HashSet<usize> = slots
        .iter()
        .zip(decisions)
        .filter(|(_, d)| d["translatable"] == false)
        .map(|(s, _)| s.id)
        .collect();
    for (slot, d) in slots.iter().zip(decisions) {
        if !excluded.contains(&slot.id) || !f.in_tree(slot.id, 0) {
            continue;
        }
        let mut ancestor = f.nodes[slot.id].parent;
        let mut block = None;
        while let Some(i) = ancestor {
            if matches!(
                tag_name(&f.nodes[i].kind),
                "p" | "li" | "blockquote" | "h1" | "h2" | "h3" | "h4" | "h5" | "h6"
            ) {
                block = Some(i);
                break;
            }
            ancestor = f.nodes[i].parent;
        }
        if let Some(b) = block.filter(|&b| {
            slots
                .iter()
                .filter(|s| f.in_tree(s.id, b))
                .all(|s| excluded.contains(&s.id))
        }) {
            f.nodes[b].removed = true;
        } else {
            f.nodes[slot.id].removed = true;
        }
        removed.push(d.clone());
    }
    (
        if removed.is_empty() {
            raw.to_owned()
        } else {
            f.html()
        },
        removed,
    )
}
/// Provider markers operate on the full document, as in the original bundle.
pub(crate) fn provider_mark(raw: &str) -> (String, Vec<serde_json::Value>) {
    if raw.is_empty() {
        return (String::new(), Vec::new());
    }
    let mut f = Fragment::new(raw);
    let slots = f.visible_slots(0);
    let mut units = Vec::new();
    for (domain, slot) in slots.into_iter().enumerate() {
        let parent = f.nodes[slot.id].parent.expect("visible slot parent");
        let pieces = crate::source_snapshot::split(&slot.text, 480).expect("positive constant");
        let domain = format!("{}:{:06}", slot.parent, domain + 1);
        let mut replacement = Vec::new();
        for piece in pieces {
            if !trim(&piece).is_empty() {
                let id = format!("{:06}", units.len());
                let hash = crate::chapter_context::sha(&piece);
                for marker in [format!(" TSEG_{id} "), format!(" TSRC_{} ", &hash[..12])] {
                    let n = f.nodes.len();
                    f.nodes.push(Node {
                        kind: Kind::Comment(marker),
                        parent: Some(parent),
                        children: Vec::new(),
                        removed: false,
                    });
                    replacement.push(n);
                }
                units.push(json!({"unit_id":id,"source_text":piece,"render_domain_id":domain}));
            }
            let n = f.nodes.len();
            f.nodes.push(Node {
                kind: Kind::Text(piece),
                parent: Some(parent),
                children: Vec::new(),
                removed: false,
            });
            replacement.push(n);
        }
        let siblings = &mut f.nodes[parent].children;
        if let Some(i) = siblings.iter().position(|&c| c == slot.id) {
            siblings.splice(i..i + 1, replacement);
        }
        f.nodes[slot.id].removed = true;
    }
    (f.html(), units)
}

// The original render plan owns the DOM; provider text is never parsed as HTML.
pub(crate) fn render_marked_source(
    raw: &str,
    replacements: &[(Vec<String>, Option<String>)],
) -> Result<String> {
    static MARKERS: OnceLock<(Regex, Regex)> = OnceLock::new();
    let (marker, hash) = MARKERS.get_or_init(|| {
        (
            Regex::new(r"^\s*TSEG_(\d{6})\s*$").unwrap(),
            Regex::new(r"^\s*TSRC_[0-9a-fA-F]{12}\s*$").unwrap(),
        )
    });
    let mut f = Fragment::parse(raw, true);
    let mut nodes = std::collections::HashMap::new();
    for (i, node) in f.nodes.iter().enumerate() {
        let Kind::Comment(s) = &node.kind else {
            continue;
        };
        let Some(m) = marker.captures(s) else {
            continue;
        };
        let Some(parent) = node.parent else {
            continue;
        };
        let siblings = &f.nodes[parent].children;
        let pos = siblings
            .iter()
            .position(|&id| id == i)
            .ok_or("missing TSEG sibling")?;
        let mut next = siblings.get(pos + 1).copied();
        if next.is_some_and(|id| matches!(&f.nodes[id].kind,Kind::Comment(s) if hash.is_match(s))) {
            next = siblings.get(pos + 2).copied();
        }
        let target = next
            .filter(|&id| matches!(&f.nodes[id].kind, Kind::Text(_) | Kind::Doctype(_)))
            .ok_or_else(|| format!("Не найден immutable source text node для atom {}.", &m[1]))?;
        nodes.insert(m[1].to_owned(), target);
    }
    for (ids, replacement) in replacements {
        let targets = ids
            .iter()
            .map(|a| {
                nodes
                    .get(a)
                    .copied()
                    .ok_or_else(|| format!("Render plan не нашел source atom: {a}."))
            })
            .collect::<std::result::Result<Vec<_>, _>>()?;
        let Some(text) = replacement else {
            continue;
        };
        let first = *targets.first().ok_or("empty render scope")?;
        let original = match &f.nodes[first].kind {
            Kind::Text(s) | Kind::Doctype(s) => s.as_str(),
            _ => return Err("invalid source node".into()),
        };
        let left = &original[..original.len()
            - original
                .trim_start_matches(crate::book_text::py_space)
                .len()];
        let right = &original[original.trim_end_matches(crate::book_text::py_space).len()..];
        f.nodes[first].kind = Kind::Text(format!("{left}{text}{right}"));
        for &id in &targets[1..] {
            f.nodes[id].kind = Kind::Text(String::new());
        }
    }
    Ok(f.html())
}

// Placeholder maps and recovery follow PromptBuilder and ResponseParser.
fn media_tag(n: &str) -> bool {
    matches!(n, "img" | "svg" | "picture")
}
fn cp(s: &str) -> usize {
    s.chars().count()
}
impl Fragment {
    fn markup(&self, id: usize) -> String {
        let mut s = String::new();
        self.render(id, &mut s, false);
        s
    }
    fn contents(&self, id: usize) -> String {
        let mut s = String::new();
        for &c in &self.nodes[id].children {
            self.render(c, &mut s, false);
        }
        s
    }
    fn order(&self, root: usize) -> Vec<usize> {
        let mut out = Vec::new();
        let mut stack = vec![root];
        while let Some(id) = stack.pop() {
            if self.nodes[id].removed {
                continue;
            }
            out.push(id);
            stack.extend(self.nodes[id].children.iter().rev().copied());
        }
        out
    }
    fn parent_named(&self, id: usize, matching: impl Fn(&str) -> bool) -> Option<usize> {
        let mut p = self.nodes[id].parent;
        while let Some(i) = p {
            if matching(tag_name(&self.nodes[i].kind)) {
                return Some(i);
            }
            p = self.nodes[i].parent;
        }
        None
    }
    fn position(&self, id: usize) -> &'static str {
        let Some(p) = self.nodes[id].parent else {
            return "MIDDLE";
        };
        let s = &self.nodes[p].children;
        let Some(pos) = s.iter().position(|&i| i == id) else {
            return "MIDDLE";
        };
        let nonempty = |i: usize| {
            !self.nodes[i].removed
                && match &self.nodes[i].kind {
                    Kind::Text(s) | Kind::Comment(s) | Kind::Doctype(s) => !trim(s).is_empty(),
                    _ => true,
                }
        };
        let prev = s[..pos].iter().copied().any(nonempty);
        let next = s[pos + 1..].iter().copied().any(nonempty);
        match (prev, next) {
            (false, true) => "START",
            (true, false) => "END",
            (false, false) => "SOLO",
            _ => "MIDDLE",
        }
    }
    fn parent_tag(&self, id: usize) -> &str {
        self.nodes[id]
            .parent
            .map(|p| tag_name(&self.nodes[p].kind))
            .unwrap_or("body")
    }
    fn get_text(&self, root: usize) -> String {
        self.order(root)
            .into_iter()
            .filter_map(|id| {
                let Kind::Text(s) = &self.nodes[id].kind else {
                    return None;
                };
                let hidden = self.parent_named(id, |n| {
                    matches!(n, "script" | "style" | "template" | "rt" | "rp")
                });
                if hidden.is_some() {
                    None
                } else {
                    Some(s.as_str())
                }
            })
            .collect()
    }
    fn replace_with_comment(&mut self, id: usize, text: String) {
        if let Some(p) = self.nodes[id].parent {
            let i = self.nodes.len();
            self.nodes.push(Node {
                kind: Kind::Comment(text),
                parent: Some(p),
                children: vec![],
                removed: false,
            });
            if let Some(k) = self.nodes[p].children.iter().position(|&c| c == id) {
                self.nodes[p].children[k] = i;
                self.nodes[id].parent = None;
            }
        }
    }
    fn import_node(&mut self, source: &Fragment, id: usize, parent: usize) -> usize {
        let kind = match &source.nodes[id].kind {
            Kind::Root => Kind::Root,
            Kind::Text(s) => Kind::Text(s.clone()),
            Kind::Comment(s) => Kind::Comment(s.clone()),
            Kind::Doctype(s) => Kind::Doctype(s.clone()),
            Kind::Tag(n, a, v) => Kind::Tag(n.clone(), a.clone(), *v),
        };
        let next = self.nodes.len();
        self.nodes.push(Node {
            kind,
            parent: Some(parent),
            children: vec![],
            removed: false,
        });
        for &child in &source.nodes[id].children {
            if source.nodes[child].removed {
                continue;
            }
            let i = self.import_node(source, child, next);
            self.nodes[next].children.push(i);
        }
        next
    }
    fn siblings_tag(&self, id: usize, before: bool) -> Option<usize> {
        let p = self.nodes[id].parent?;
        let children = &self.nodes[p].children;
        let pos = children.iter().position(|&i| i == id)?;
        let is_tag =
            |&i: &usize| matches!(self.nodes[i].kind, Kind::Tag(..)) && !self.nodes[i].removed;
        if before {
            children[..pos].iter().rev().copied().find(is_tag)
        } else {
            children[pos + 1..].iter().copied().find(is_tag)
        }
    }
}
pub(crate) fn prepare_placeholders(raw: &str, maps_only: bool) -> Value {
    let mut f = Fragment::parse(raw, true);
    let mut media = serde_json::Map::new();
    let mut links = serde_json::Map::new();
    let tags = f
        .order(0)
        .into_iter()
        .filter(|&id| media_tag(name(&f.nodes[id].kind)))
        .collect::<Vec<_>>();
    for (i, id) in tags.into_iter().enumerate() {
        let comment = format!(" MEDIA_{i} ");
        let marker = format!("<!--{comment}-->");
        media.insert(
            marker,
            json!({"tag_str":f.markup(id),"parent_tag":f.parent_tag(id),"rel_pos":f.position(id)}),
        );
        if !maps_only {
            f.replace_with_comment(id, comment);
        }
    }
    let anchors = f
        .order(0)
        .into_iter()
        .filter(|&id| name(&f.nodes[id].kind) == "a")
        .collect::<Vec<_>>();
    for id in anchors {
        let pid = format!("link_{}", links.len());
        let tag = f.markup(id);
        let inner = f.contents(id);
        if (cp(&tag) as i64 - cp(&inner) as i64 - 5 - cp(&format!("id=\"{pid}\"")) as i64) < 10 {
            continue;
        }
        links.insert(pid.clone(),json!({"tag_str":tag,"text":f.get_text(id),"parent_tag":f.parent_tag(id),"rel_pos":f.position(id)}));
        if !maps_only {
            if let Kind::Tag(_, a, _) = &mut f.nodes[id].kind {
                a.clear();
                a.insert("id".into(), pid);
            }
        }
    }
    json!({"content_with_placeholders":if maps_only{raw.to_owned()}else{f.html()},"media_map":media,"link_map":links})
}
fn map_order(key: &str) -> usize {
    key.trim_end_matches(" -->")
        .rsplit('_')
        .next()
        .and_then(|n| n.parse().ok())
        .unwrap_or(usize::MAX)
}
pub(crate) fn restore_placeholders(translated: &str, prepared: &Value) -> String {
    let mut restored = translated.to_owned();
    let mut lost = Vec::new();
    let mut media = prepared["media_map"]
        .as_object()
        .map(|o| o.iter().collect::<Vec<_>>())
        .unwrap_or_default();
    media.sort_by_key(|(k, _)| map_order(k));
    for (marker, data) in media {
        if restored.contains(marker.as_str()) {
            restored = restored.replace(marker.as_str(), field(data, "tag_str"));
        } else {
            lost.push((marker, data));
        }
    }
    let links = prepared["link_map"].as_object();
    if links.is_none_or(|o| o.is_empty()) && lost.is_empty() {
        return restored;
    }
    let mut target = Fragment::parse(&restored, true);
    if let Some(links) = links {
        let anchors = target
            .order(0)
            .into_iter()
            .filter(|&id| name(&target.nodes[id].kind) == "a")
            .collect::<Vec<_>>();
        for id in anchors {
            let pid = match &target.nodes[id].kind {
                Kind::Tag(_, a, _) => a.get("id").cloned().unwrap_or_default(),
                _ => continue,
            };
            if !pid.starts_with("link_") {
                continue;
            }
            let Some(data) = links.get(&pid) else {
                continue;
            };
            let original = Fragment::new(field(data, "tag_str"));
            let Some(a) = original.first(0, &["a"]) else {
                continue;
            };
            if let Kind::Tag(_, attrs, _) = &original.nodes[a].kind {
                if let Kind::Tag(_, target_attrs, _) = &mut target.nodes[id].kind {
                    *target_attrs = attrs.clone();
                }
            }
            if target.nodes[id].children.is_empty() {
                for &child in &original.nodes[a].children {
                    let c = target.import_node(&original, child, id);
                    target.nodes[id].children.push(c);
                }
            }
        }
        // Missing links are not reconstructed: Python intentionally avoids
        // inserting a second copy of the source-language anchor text.
    }
    if lost.is_empty() {
        return target.html();
    }
    let original = Fragment::parse(field(prepared, "content_with_placeholders"), true);
    let original_order = original.order(0);
    let total_orig = cp(&original.get_text(0));
    for (marker, data) in lost {
        let marker_text = trim(marker.trim_start_matches("<!--").trim_end_matches("-->"));
        let Some(marker_index) = original_order.iter().position(
            |&id| matches!(&original.nodes[id].kind,Kind::Comment(s) if trim(s)==marker_text),
        ) else {
            continue;
        };
        let expected = field(data, "parent_tag");
        let rel = field(data, "rel_pos");
        let text_nodes = target
            .order(0)
            .into_iter()
            .filter(|&id| raw_slot(&target.nodes[id].kind).is_some())
            .collect::<Vec<_>>();
        let total_trans = text_nodes
            .iter()
            .map(|&id| cp(raw_slot(&target.nodes[id].kind).unwrap()))
            .sum::<usize>();
        let mut node = None;
        if total_orig > 0 && total_trans > 0 {
            let before = original_order[..marker_index]
                .iter()
                .filter_map(|&id| raw_slot(&original.nodes[id].kind))
                .map(cp)
                .sum::<usize>();
            let at =
                (total_trans as f64 * (before as f64 / total_orig as f64).clamp(0.0, 1.0)) as usize;
            let mut cursor = 0;
            for id in text_nodes {
                cursor += cp(raw_slot(&target.nodes[id].kind).unwrap());
                if cursor >= at {
                    node = Some(id);
                    break;
                }
            }
        }
        let block = node.and_then(|id| {
            target.parent_named(id, |n| {
                matches!(
                    n,
                    "p" | "div" | "h1" | "h2" | "h3" | "h4" | "h5" | "h6" | "li" | "blockquote"
                )
            })
        });
        let mut anchor = node
            .and_then(|id| {
                if expected.is_empty() {
                    block
                } else {
                    target.parent_named(id, |n| n == expected)
                }
            })
            .or(block);
        if let Some(b) = block {
            if !expected.is_empty()
                && tag_name(&target.nodes[b].kind) != expected
                && anchor == Some(b)
            {
                anchor = target
                    .siblings_tag(b, true)
                    .filter(|&i| tag_name(&target.nodes[i].kind) == expected)
                    .or_else(|| {
                        target
                            .siblings_tag(b, false)
                            .filter(|&i| tag_name(&target.nodes[i].kind) == expected)
                    })
                    .or(anchor);
            }
        }
        if anchor.is_none() && !expected.is_empty() {
            let candidates = target
                .order(0)
                .into_iter()
                .filter(|&id| name(&target.nodes[id].kind) == expected)
                .collect::<Vec<_>>();
            anchor = if matches!(rel, "START" | "SOLO" | "MIDDLE") {
                candidates.first().copied()
            } else {
                candidates.last().copied()
            };
        }
        let Some(anchor) = anchor.or_else(|| target.first(0, &["body"])) else {
            continue;
        };
        let media = Fragment::new(field(data, "tag_str"));
        let Some(tag) = media.first(0, &["img", "svg", "picture"]) else {
            continue;
        };
        let mut parent = anchor;
        let mut pos = target.nodes[anchor].children.len();
        if matches!(rel, "START" | "SOLO") {
            pos = 0;
        } else if rel != "END" && block == Some(anchor) {
            if let Some(n) = node {
                let point = if target.nodes[n].parent == Some(anchor) {
                    n
                } else {
                    target.nodes[n].parent.unwrap_or(n)
                };
                if let Some(p) = target.nodes[point].parent {
                    if let Some(i) = target.nodes[p].children.iter().position(|&id| id == point) {
                        parent = p;
                        pos = i;
                    }
                }
            }
        }
        let inserted = target.import_node(&media, tag, parent);
        target.nodes[parent].children.insert(pos, inserted);
    }
    target.html()
}
