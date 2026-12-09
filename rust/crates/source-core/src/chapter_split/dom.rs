//! Clone and merge the source-owned DOM container identified by a tag path.
use super::boundary::{find, Cut, Target};
use crate::{
    book_text::Result,
    chapter_context::field,
    html_dom::{name, Fragment, Kind},
    source_snapshot::provider_bundle,
};

#[derive(Debug, PartialEq, Eq)]
pub struct Split {
    pub left: String,
    pub right: String,
    pub merge_path: Vec<usize>,
}

fn tags(f: &Fragment, parent: usize) -> impl Iterator<Item = usize> + '_ {
    f.nodes[parent]
        .children
        .iter()
        .copied()
        .filter(|id| !f.nodes[*id].removed && matches!(f.nodes[*id].kind, Kind::Tag(..)))
}

fn tag_path(f: &Fragment, root: usize, mut current: usize) -> Result<Vec<usize>> {
    let mut path = Vec::new();
    while current != root {
        let parent = f.nodes[current].parent.ok_or("split outside root")?;
        path.push(
            tags(f, parent)
                .position(|id| id == current)
                .ok_or("split container not a tag")?,
        );
        current = parent;
    }
    path.reverse();
    Ok(path)
}

fn locate(f: &Fragment, path: &[usize]) -> Result<usize> {
    let mut node = f.root();
    for &index in path {
        node = tags(f, node).nth(index).ok_or("split merge path missing")?;
    }
    Ok(node)
}

fn keep(f: &mut Fragment, container: usize, cut: Cut, left: bool) -> Result<()> {
    let children = f.nodes[container].children.clone();
    let boundary = match cut {
        Cut::Between(i) => i,
        Cut::Text(i, offset) => {
            let id = *children.get(i).ok_or("split text index")?;
            let Kind::Text(text) = &mut f.nodes[id].kind else {
                return Err("split text node changed".into());
            };
            let byte = text
                .char_indices()
                .nth(offset)
                .map(|(i, _)| i)
                .ok_or("split text offset")?;
            *text = if left {
                text[..byte].to_owned()
            } else {
                text[byte..].to_owned()
            };
            if left {
                i + 1
            } else {
                i
            }
        }
    };
    let removed = if left {
        &children[boundary..]
    } else {
        &children[..boundary]
    };
    for &id in removed {
        f.nodes[id].removed = true;
    }
    Ok(())
}

fn split(raw: &str, target: Target) -> Result<Option<Split>> {
    let mut left = Fragment::new(raw);
    let root = left.root();
    let Some(boundary) = find(&left, root, target, 0)? else {
        return Ok(None);
    };
    let path = tag_path(&left, root, boundary.container)?;
    let mut right = Fragment::new(raw);
    let right_container = locate(&right, &path)?;
    keep(&mut left, boundary.container, boundary.cut, true)?;
    keep(&mut right, right_container, boundary.cut, false)?;
    if left.text(0, "").is_empty() || right.text(0, "").is_empty() {
        return Ok(None);
    }
    Ok(Some(Split {
        left: left.html(),
        right: right.html(),
        merge_path: path,
    }))
}

pub fn by_units(raw: &str, target: usize) -> Result<Option<Split>> {
    split(raw, Target::Units(target))
}

pub fn by_ratio(raw: &str, ratio: f64) -> Result<Option<Split>> {
    if !ratio.is_finite() {
        return Err("invalid split ratio".into());
    }
    let ratio = if ratio == 0.0 {
        0.5
    } else {
        ratio.clamp(0.05, 0.95)
    };
    split(raw, Target::Ratio(ratio))
}

pub fn merge(left: &str, right: &str, path: &[usize]) -> Result<String> {
    let mut l = Fragment::new(left);
    let r = Fragment::new(right);
    let lc = locate(&l, path)?;
    let rc = locate(&r, path)?;
    if name(&l.nodes[lc].kind) != name(&r.nodes[rc].kind) {
        return Err("split merge container tag mismatch".into());
    }
    for &child in &r.nodes[rc].children {
        if !r.nodes[child].removed {
            let id = l.import_node(&r, child, lc);
            l.nodes[lc].children.push(id);
        }
    }
    Ok(l.html())
}

pub(super) fn texts(html: &str) -> Vec<String> {
    provider_bundle(html)
        .1
        .iter()
        .map(|unit| field(unit, "source_text"))
        .collect()
}

/// Python plans using the balanced minimum-leaf target; also prove that
/// concatenating leaf source units exactly reproduces the parent order.
pub(super) fn balanced(raw: &str, parent: &[String], cap: usize) -> Result<Option<Split>> {
    if cap == 0 || parent.len() <= cap {
        return Ok(None);
    }
    let leaves = parent.len().div_ceil(cap).max(2);
    let target = ((parent.len() as f64 / leaves as f64).round_ties_even() as usize).clamp(1, cap);
    let chosen = match by_units(raw, target)? {
        Some(split) => Some(split),
        None => by_ratio(raw, target as f64 / parent.len() as f64)?,
    };
    let Some(chosen) = chosen else {
        return Ok(None);
    };
    let mut left = texts(&chosen.left);
    let right = texts(&chosen.right);
    if left.is_empty() || right.is_empty() || left.len().max(right.len()) >= parent.len() {
        return Ok(None);
    }
    left.extend(right);
    if left != parent {
        return Err("split duplicates or changes canonical source units".into());
    }
    Ok(Some(chosen))
}
