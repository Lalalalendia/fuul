//! Provider markers and source-owned text replacement.
use crate::{
    book_text::{trim, Result},
    html_dom::{Fragment, Kind, Node},
    html_slots::visible_slots,
};
use regex::Regex;
use serde_json::json;
use std::sync::OnceLock;

/// Provider markers operate on the full document, as in the original bundle.
pub(crate) fn provider_mark(raw: &str) -> (String, Vec<serde_json::Value>) {
    provider_mark_scope(raw, false)
}

// Owned chapter execution uses exactly the canonical body scope. Keep the
// legacy standalone full-document provider API unchanged.
pub(crate) fn provider_mark_body(raw: &str) -> (String, Vec<serde_json::Value>) {
    provider_mark_scope(raw, true)
}

fn provider_mark_scope(raw: &str, body_only: bool) -> (String, Vec<serde_json::Value>) {
    if raw.is_empty() {
        return (String::new(), Vec::new());
    }
    let mut f = Fragment::new(raw);
    let root = if body_only { f.root() } else { 0 };
    let slots = visible_slots(&f, root);
    let mut units = Vec::new();
    for (domain, slot) in slots.into_iter().enumerate() {
        let parent = f.nodes[slot.id].parent.expect("visible slot parent");
        let pieces = crate::text_units::split(&slot.text, 480).expect("positive constant");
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
