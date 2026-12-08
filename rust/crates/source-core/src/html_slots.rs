//! Immutable DOM slots and explicit removal decisions.
use crate::{book_text::trim, html_dom::{raw_slot, tag_name, Fragment, Kind}};

#[derive(Clone, Debug)]
pub(crate) struct DomSlot {
    pub id: usize,
    pub text: String,
    pub parent: String,
    pub path: String,
    pub tag_path: Vec<usize>,
    pub ordinal: usize,
}
impl Fragment {
    pub(crate) fn visible_slots(&self, root: usize) -> Vec<DomSlot> {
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
