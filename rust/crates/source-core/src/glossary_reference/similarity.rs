//! RapidFuzz-style token-set score for already cleaned word sequences.
use std::collections::BTreeSet;

fn ratio(a: &str, b: &str) -> f64 {
    let a: Vec<char> = a.chars().collect();
    let b: Vec<char> = b.chars().collect();
    let total = a.len() + b.len();
    if total == 0 {
        return 100.0;
    }
    let mut row = vec![0usize; b.len() + 1];
    for x in a {
        let mut diagonal = 0;
        for (i, y) in b.iter().enumerate() {
            let previous = row[i + 1];
            row[i + 1] = if x == *y {
                diagonal + 1
            } else {
                row[i].max(previous)
            };
            diagonal = previous;
        }
    }
    200.0 * row[b.len()] as f64 / total as f64
}

pub(super) fn token_set_ratio(a: &str, b: &str) -> f64 {
    let a: BTreeSet<&str> = a.split_whitespace().collect();
    let b: BTreeSet<&str> = b.split_whitespace().collect();
    if a.is_empty() || b.is_empty() {
        return 0.0;
    }
    let common = a.intersection(&b).copied().collect::<Vec<_>>();
    if !common.is_empty() && (common.len() == a.len() || common.len() == b.len()) {
        return 100.0;
    }
    let left = common
        .iter()
        .copied()
        .chain(a.difference(&b).copied())
        .collect::<Vec<_>>()
        .join(" ");
    let right = common
        .iter()
        .copied()
        .chain(b.difference(&a).copied())
        .collect::<Vec<_>>()
        .join(" ");
    let intersection = common.join(" ");
    ratio(&left, &right)
        .max(ratio(&intersection, &left))
        .max(ratio(&intersection, &right))
}
