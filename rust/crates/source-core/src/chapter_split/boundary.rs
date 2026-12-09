//! Original closest-unit and visible-text split selection. Code-point
//! offsets are converted only when slicing Rust UTF-8 strings.
use crate::{
    book_text::{trim, Result},
    html_dom::{name, Fragment, Kind},
    source_snapshot::{provider_bundle, MAX_SOURCE_UNIT_CHARS},
    text_units,
};

#[derive(Clone, Copy)]
pub(super) enum Target {
    Units(usize),
    Ratio(f64),
}

#[derive(Clone, Copy)]
pub(super) enum Cut {
    Between(usize),
    Text(usize, usize),
}

pub(super) struct Boundary {
    pub container: usize,
    pub cut: Cut,
}

fn units(text: &str) -> Result<Vec<String>> {
    text_units::split(text, MAX_SOURCE_UNIT_CHARS)
}

fn weight(f: &Fragment, id: usize, target: Target) -> Result<usize> {
    Ok(match &f.nodes[id].kind {
        Kind::Comment(_) => 0,
        Kind::Text(text) | Kind::Doctype(text) => match target {
            Target::Units(_) => units(text)?.iter().filter(|s| !trim(s).is_empty()).count(),
            Target::Ratio(_) => trim(text).chars().count(),
        },
        Kind::Tag(..) | Kind::Root => match target {
            Target::Units(_) => provider_bundle(&f.markup(id)).1.len(),
            Target::Ratio(_) => f.text(id, "").chars().count(),
        },
    })
}

fn closest(weights: &[usize], target: Target) -> Option<usize> {
    let total: usize = weights.iter().sum();
    let desired = match target {
        Target::Units(n) => n.max(1).min(total.saturating_sub(1).max(1)) as f64,
        Target::Ratio(ratio) => total as f64 * ratio,
    };
    let mut left = 0usize;
    let mut best: Option<(f64, usize)> = None;
    for (i, &weight) in weights
        .iter()
        .enumerate()
        .take(weights.len().saturating_sub(1))
    {
        left += weight;
        if left > 0 && left < total {
            let score = (left as f64 - desired).abs();
            if best.is_none_or(|(old, _)| score < old) {
                best = Some((score, i + 1));
            }
        }
    }
    best.map(|(_, boundary)| boundary)
}

fn text_unit_offset(text: &str, target: usize) -> Result<Option<usize>> {
    let parts = units(text)?;
    let meaningful = parts
        .iter()
        .enumerate()
        .filter(|(_, s)| !trim(s).is_empty())
        .map(|(i, _)| i)
        .collect::<Vec<_>>();
    if meaningful.len() < 2 {
        return Ok(None);
    }
    let i = meaningful[target.max(1).min(meaningful.len() - 1)];
    Ok(Some(parts[..i].iter().map(|s| s.chars().count()).sum()))
}

fn separator_offsets(chars: &[char], mid: usize, start: usize, end: usize) -> Vec<usize> {
    let mut candidates = Vec::new();
    for separator in ["\n\n", "。", "！", "？", ". ", "! ", "? ", "; ", ", ", " "] {
        let sep = separator.chars().collect::<Vec<_>>();
        let left_end = (mid + 1).min(chars.len());
        let right_end = (end + 1).min(chars.len());
        for (lo, hi, reverse) in [(start, left_end, true), (mid, right_end, false)] {
            if hi < sep.len() || lo > hi - sep.len() {
                continue;
            }
            let mut range = lo..=hi - sep.len();
            let found = if reverse {
                range.rfind(|i| chars[*i..*i + sep.len()] == sep)
            } else {
                range.find(|i| chars[*i..*i + sep.len()] == sep)
            };
            if let Some(i) = found {
                candidates.push(i + sep.len());
            }
        }
    }
    candidates
}

fn text_ratio_offset(text: &str, ratio: f64) -> Option<usize> {
    if trim(text).chars().count() <= MAX_SOURCE_UNIT_CHARS {
        return None;
    }
    let chars = text.chars().collect::<Vec<_>>();
    let mid = ((chars.len() as f64 * ratio) as usize).clamp(1, chars.len() - 1);
    let radius = (chars.len() / 10).clamp(32, 1200);
    let start = mid.saturating_sub(radius).max(1);
    let end = mid.saturating_add(radius).min(chars.len() - 1);
    Some(
        separator_offsets(&chars, mid, start, end)
            .into_iter()
            .filter(|offset| *offset > 0 && *offset < chars.len())
            .min_by_key(|offset| offset.abs_diff(mid))
            .unwrap_or(mid),
    )
}

pub(super) fn find(
    f: &Fragment,
    container: usize,
    target: Target,
    depth: usize,
) -> Result<Option<Boundary>> {
    if depth > 128 {
        return Err("split DOM depth limit".into());
    }
    let children = &f.nodes[container].children;
    let weights = children
        .iter()
        .map(|id| weight(f, *id, target))
        .collect::<Result<Vec<_>>>()?;
    let target = match target {
        Target::Units(n) => Target::Units(
            n.max(1)
                .min(weights.iter().sum::<usize>().saturating_sub(1).max(1)),
        ),
        _ => target,
    };
    if let Some(i) = closest(&weights, target) {
        return Ok(Some(Boundary {
            container,
            cut: Cut::Between(i),
        }));
    }
    for (i, &child) in children.iter().enumerate() {
        let Kind::Text(text) = &f.nodes[child].kind else {
            continue;
        };
        let offset = match target {
            Target::Units(n) => text_unit_offset(text, n)?,
            Target::Ratio(ratio) => text_ratio_offset(text, ratio),
        };
        if let Some(offset) = offset.filter(|offset| *offset > 0 && *offset < text.chars().count())
        {
            return Ok(Some(Boundary {
                container,
                cut: Cut::Text(i, offset),
            }));
        }
    }
    for (i, &child) in children.iter().enumerate() {
        if !matches!(f.nodes[child].kind, Kind::Tag(..))
            || matches!(name(&f.nodes[child].kind), "script" | "style")
        {
            continue;
        }
        let nested = match target {
            Target::Units(n) if weights[i] > 1 => Target::Units(n.min(weights[i] - 1)),
            Target::Units(_) => continue,
            ratio => ratio,
        };
        if let Some(found) = find(f, child, nested, depth + 1)? {
            return Ok(Some(found));
        }
    }
    Ok(None)
}
