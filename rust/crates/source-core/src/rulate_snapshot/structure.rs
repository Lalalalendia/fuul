//! Conservative visible text/paragraph checks. No guessed reconstruction of suspect HTML.
use crate::html_dom::{name, Fragment, Kind};
use serde_json::{json, Value};

const BLOCKS: &[&str] = &[
    "p",
    "div",
    "li",
    "blockquote",
    "section",
    "article",
    "pre",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "tr",
];

fn walk(tree: &Fragment, id: usize, pre: bool, blocks: bool, out: &mut String) {
    let node = &tree.nodes[id];
    match &node.kind {
        Kind::Text(s) => {
            let s = s.replace('\u{a0}', " ");
            if !pre && blocks {
                let mut ws = false;
                for ch in s.chars() {
                    if ch.is_whitespace() {
                        if !ws {
                            out.push(' ');
                        }
                        ws = true;
                    } else {
                        out.push(ch);
                        ws = false;
                    }
                }
            } else {
                out.push_str(&s);
            }
        }
        Kind::Root | Kind::Tag(..) => {
            let tag = name(&node.kind);
            if matches!(tag, "script" | "style" | "template") {
                return;
            }
            if tag == "br" {
                out.push('\n');
                return;
            }
            let boundary = BLOCKS.contains(&tag);
            if boundary {
                out.push('\n');
            }
            for &child in &node.children {
                walk(tree, child, pre || tag == "pre", blocks, out);
            }
            if boundary {
                out.push('\n');
            }
        }
        _ => {}
    }
}

pub fn inspect(html: &str) -> Value {
    let html = html.trim();
    let tree = Fragment::new(html);
    let blocks = tree.nodes.iter().any(|n| BLOCKS.contains(&name(&n.kind)));
    let mut raw = String::new();
    walk(&tree, 0, false, blocks, &mut raw);
    let paragraphs = raw
        .replace("\r\n", "\n")
        .replace('\r', "\n")
        .split('\n')
        .map(|p| p.split_whitespace().collect::<Vec<_>>().join(" "))
        .filter(|p| !p.is_empty())
        .collect::<Vec<_>>();
    let compact = paragraphs
        .iter()
        .flat_map(|p| p.chars())
        .filter(|c| !c.is_whitespace())
        .collect::<String>();
    let length = compact.chars().count();
    let longest = paragraphs
        .iter()
        .map(|p| p.chars().filter(|c| !c.is_whitespace()).count())
        .max()
        .unwrap_or(0);
    let ratio = if length == 0 {
        0.0
    } else {
        longest as f64 / length as f64
    };
    let reason = if length == 0 {
        "empty chapter"
    } else if length >= 1800 && (paragraphs.len() <= 2 || (longest >= 1600 && ratio >= 0.75)) {
        "long unbroken paragraph"
    } else if length >= 1200 && longest >= 1100 && ratio >= 0.95 {
        "almost all text in one paragraph"
    } else {
        ""
    };
    json!({"html":html,"paragraphs":paragraphs,"text_compact":compact,"text_length":length,
        "longest_paragraph":longest,"suspicious":!reason.is_empty(),"reason":reason})
}
