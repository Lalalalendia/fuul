//! Shared HTML fragment tree and traversal. No translation or publication policy.
use crate::book_text::trim;
use html5gum::{DefaultEmitter, Token, Tokenizer};
use regex::Regex;
use std::{collections::BTreeMap, sync::OnceLock};

#[derive(Debug)]
pub(crate) enum Kind {
    Root,
    Tag(String, BTreeMap<String, String>, bool),
    Text(String),
    Comment(String),
    Doctype(String),
}
#[derive(Debug)]
pub(crate) struct Node {
    pub(crate) kind: Kind,
    pub(crate) parent: Option<usize>,
    pub(crate) children: Vec<usize>,
    pub(crate) removed: bool,
}
pub(crate) struct Fragment {
    pub(crate) nodes: Vec<Node>,
}
pub(crate) fn name(kind: &Kind) -> &str {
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
pub(crate) fn tag_name(kind: &Kind) -> &str {
    match kind {
        Kind::Root => "[document]",
        Kind::Tag(n, _, _) => n,
        _ => "",
    }
}
pub(crate) fn raw_slot(kind: &Kind) -> Option<&str> {
    match kind {
        Kind::Text(s) | Kind::Doctype(s) => Some(s),
        _ => None,
    }
}
impl Fragment {
    pub(crate) fn new(raw: &str) -> Self {
        Self::parse(raw, false)
    }
    // Python html.parser treats literal comments inside <title> as nodes;
    // HTML5 tokenization instead returns RCDATA. Recover only source-owned
    // marker comments in the render path, without changing ordinary parsing.
    pub(crate) fn parse(raw: &str, marked: bool) -> Self {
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
                Token::String(s) => f.append_text(parent, &stack, &s, raw, marked),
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
    fn append_text(
        &mut self,
        parent: usize,
        stack: &[usize],
        bytes: &[u8],
        raw: &str,
        marked: bool,
    ) {
        let mut s = String::from_utf8_lossy(bytes).into_owned();
        if !s.is_empty()
            && s.chars()
                .all(|c| matches!(c, ' ' | '\t' | '\n' | '\r' | '\u{c}'))
            && !stack
                .iter()
                .any(|id| matches!(name(&self.nodes[*id].kind), "pre" | "textarea"))
        {
            s = if s.contains('\n') {
                "\n".into()
            } else {
                " ".into()
            };
        }
        if marked && name(&self.nodes[parent].kind) == "title" {
            static TITLE_MARKERS: OnceLock<Regex> = OnceLock::new();
            let re = TITLE_MARKERS.get_or_init(|| {
                Regex::new(r"<!--(\s*(?:TSEG_\d{6}|TSRC_[0-9a-fA-F]{12})\s*)-->").unwrap()
            });
            let mut last = 0;
            for m in re.captures_iter(&s) {
                let full = m.get(0).unwrap();
                if !raw.contains(full.as_str()) {
                    continue;
                }
                if full.start() > last {
                    self.push(parent, Kind::Text(s[last..full.start()].to_owned()));
                }
                self.push(parent, Kind::Comment(m[1].to_owned()));
                last = full.end();
            }
            if last < s.len() {
                self.push(parent, Kind::Text(s[last..].to_owned()));
            }
        } else if !s.is_empty() {
            self.push(parent, Kind::Text(s));
        }

    }
    pub(crate) fn push(&mut self, parent: usize, kind: Kind) -> usize {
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
    pub(crate) fn in_tree(&self, id: usize, root: usize) -> bool {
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
    pub(crate) fn first(&self, root: usize, names: &[&str]) -> Option<usize> {
        (root + 1..self.nodes.len())
            .find(|&id| names.contains(&name(&self.nodes[id].kind)) && self.in_tree(id, root))
    }
    pub(crate) fn root(&self) -> usize {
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
    pub(crate) fn text(&self, root: usize, sep: &str) -> String {
        let mut out = Vec::new();
        self.strings(root, &mut out);
        out.join(sep)
    }
    pub(crate) fn render(&self, id: usize, out: &mut String, raw: bool) {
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
    pub(crate) fn body(&self, root: usize) -> String {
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
    pub(crate) fn html(&self) -> String {
        let mut out = String::new();
        self.render(0, &mut out, false);
        out
    }
}
impl Fragment {
    pub(crate) fn markup(&self, id: usize) -> String {
        let mut s = String::new();
        self.render(id, &mut s, false);
        s
    }
    pub(crate) fn contents(&self, id: usize) -> String {
        let mut s = String::new();
        for &c in &self.nodes[id].children {
            self.render(c, &mut s, false);
        }
        s
    }
    pub(crate) fn order(&self, root: usize) -> Vec<usize> {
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
    pub(crate) fn parent_named(&self, id: usize, matching: impl Fn(&str) -> bool) -> Option<usize> {
        let mut p = self.nodes[id].parent;
        while let Some(i) = p {
            if matching(tag_name(&self.nodes[i].kind)) {
                return Some(i);
            }
            p = self.nodes[i].parent;
        }
        None
    }
    pub(crate) fn position(&self, id: usize) -> &'static str {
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
    pub(crate) fn parent_tag(&self, id: usize) -> &str {
        self.nodes[id]
            .parent
            .map(|p| tag_name(&self.nodes[p].kind))
            .unwrap_or("body")
    }
    pub(crate) fn get_text(&self, root: usize) -> String {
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
    pub(crate) fn replace_with_comment(&mut self, id: usize, text: String) {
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
    pub(crate) fn import_node(&mut self, source: &Fragment, id: usize, parent: usize) -> usize {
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
    pub(crate) fn siblings_tag(&self, id: usize, before: bool) -> Option<usize> {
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
