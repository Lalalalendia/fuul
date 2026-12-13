//! Immutable DOM slots and explicit removal decisions.
use crate::{
    book_text::trim,
    html_dom::{raw_slot, tag_name, Fragment, Kind},
};

#[derive(Clone, Debug)]
pub(crate) struct DomSlot {
    pub id: usize,
    pub text: String,
    pub parent: String,
    pub path: String,
    pub tag_path: Vec<usize>,
    pub ordinal: usize,
}
pub(crate) fn visible_slots(fragment: &Fragment, root: usize) -> Vec<DomSlot> {
    let mut out = Vec::new();
    for (id, node) in fragment.nodes.iter().enumerate() {
        let Some(text) = raw_slot(&node.kind) else {
            continue;
        };
        if trim(text).is_empty() || !fragment.in_tree(id, root) {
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
            if matches!(tag_name(&fragment.nodes[cursor].kind), "script" | "style") {
                hidden = true;
                break;
            }
            let Some(ancestor) = fragment.nodes[cursor].parent else {
                hidden = true;
                break;
            };
            let index = fragment.nodes[ancestor]
                .children
                .iter()
                .filter(|&&c| matches!(fragment.nodes[c].kind, Kind::Tag(..)))
                .position(|&c| c == cursor)
                .unwrap_or(0);
            tags.push(index);
            names.push(format!(
                "{}[{index}]",
                tag_name(&fragment.nodes[cursor].kind)
            ));
            cursor = ancestor;
        }
        if hidden || matches!(tag_name(&fragment.nodes[root].kind), "script" | "style") {
            continue;
        }
        tags.reverse();
        names.push(tag_name(&fragment.nodes[root].kind).to_owned());
        names.reverse();
        let siblings = &fragment.nodes[parent].children;
        let raw_ordinal = siblings
            .iter()
            .take_while(|&&c| c != id)
            .filter(|&&c| raw_slot(&fragment.nodes[c].kind).is_some())
            .count();
        let ordinal = siblings
            .iter()
            .take_while(|&&c| c != id)
            .filter(|&&c| raw_slot(&fragment.nodes[c].kind).is_some_and(|s| !trim(s).is_empty()))
            .count();
        out.push(DomSlot {
            id,
            text: text.to_owned(),
            parent: tag_name(&fragment.nodes[parent].kind).to_owned(),
            path: format!("/{}/text()[{raw_ordinal}]", names.join("/")),
            tag_path: tags,
            ordinal,
        });
    }
    out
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
    (title, visible_slots(&f, root))
}
pub(crate) fn strip_source_slots(
    raw: &str,
    decisions: &[serde_json::Value],
) -> (String, Vec<serde_json::Value>) {
    let mut f = Fragment::new(raw);
    let slots = visible_slots(&f, f.root());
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

// Only mirror a simple metadata title that duplicates the original body
// heading. Distinct or structurally ambiguous metadata is retained verbatim.
pub(crate) fn mirror_duplicate_title(source: &str, translated: &str) -> String {
    let source = Fragment::new(source);
    let Some(head) = source.first(0, &["head"]) else {
        return translated.to_owned();
    };
    let Some(title) = source.first(head, &["title"]) else {
        return translated.to_owned();
    };
    let Some(heading) = source.first(source.root(), &["h1", "h2", "h3"]) else {
        return translated.to_owned();
    };
    let old = source.text(title, " ");
    if old.is_empty() || old != source.text(heading, " ") {
        return translated.to_owned();
    }
    let mut target = Fragment::new(translated);
    let Some(head) = target.first(0, &["head"]) else {
        return translated.to_owned();
    };
    let Some(title) = target.first(head, &["title"]) else {
        return translated.to_owned();
    };
    let Some(heading) = target.first(target.root(), &["h1", "h2", "h3"]) else {
        return translated.to_owned();
    };
    let new = target.text(heading, " ");
    if new.is_empty() || new == old || target.text(title, " ") != old {
        return translated.to_owned();
    }
    let [child] = target.nodes[title].children.as_slice() else {
        return translated.to_owned();
    };
    let child = *child;
    if !matches!(&target.nodes[child].kind, Kind::Text(_)) {
        return translated.to_owned();
    }
    target.nodes[child].kind = Kind::Text(new);
    target.html()
}

#[cfg(test)]
mod tests {
    use super::mirror_duplicate_title;

    #[test]
    fn mirror_only_an_exact_duplicate_document_title() {
        let source = "<html><head><title>第一章</title></head><body><h1>第一章</h1><p>原文。</p></body></html>";
        let target = "<html><head><title>第一章</title></head><body><h1>Глава 1 &amp; 2</h1><p>Текст.</p></body></html>";
        let result = mirror_duplicate_title(source, target);
        assert!(result.contains("<title>Глава 1 &amp; 2</title>"));
        assert!(result.contains("<p>Текст.</p>"));
        let distinct = source.replace("<title>第一章</title>", "<title>Книга</title>");
        assert_eq!(mirror_duplicate_title(&distinct, target), target);
        let already_translated = target.replace("<title>第一章</title>", "<title>Другое</title>");
        assert_eq!(
            mirror_duplicate_title(source, &already_translated),
            already_translated
        );
    }
}
