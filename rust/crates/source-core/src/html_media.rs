//! Provider media/link maps and positional recovery on the shared DOM.
use crate::{
    book_text::trim,
    html_dom::{name, raw_slot, tag_name, Fragment, Kind},
};
use serde_json::{json, Value};

fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}

fn media_tag(n: &str) -> bool {
    matches!(n, "img" | "svg" | "picture")
}
fn cp(s: &str) -> usize {
    s.chars().count()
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
    restore_links(&mut target, links);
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
        let node = relative_node(
            &original,
            &original_order,
            marker_index,
            total_orig,
            &target,
        );
        let (block, anchor) = select_anchor(&target, node, expected, rel);
        let Some(anchor) = anchor.or_else(|| target.first(0, &["body"])) else {
            continue;
        };
        let media = Fragment::new(field(data, "tag_str"));
        let Some(tag) = media.first(0, &["img", "svg", "picture"]) else {
            continue;
        };
        let (parent, pos) = insertion_position(&target, anchor, block, node, rel);
        let inserted = target.import_node(&media, tag, parent);
        target.nodes[parent].children.insert(pos, inserted);
    }
    target.html()
}

fn restore_links(target: &mut Fragment, links: Option<&serde_json::Map<String, Value>>) {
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
}

fn relative_node(
    original: &Fragment,
    original_order: &[usize],
    marker_index: usize,
    total_orig: usize,
    target: &Fragment,
) -> Option<usize> {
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
    node
}

fn select_anchor(
    target: &Fragment,
    node: Option<usize>,
    expected: &str,
    rel: &str,
) -> (Option<usize>, Option<usize>) {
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
        if !expected.is_empty() && tag_name(&target.nodes[b].kind) != expected && anchor == Some(b)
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
    (block, anchor)
}

fn insertion_position(
    target: &Fragment,
    anchor: usize,
    block: Option<usize>,
    node: Option<usize>,
    rel: &str,
) -> (usize, usize) {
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
    (parent, pos)
}
