//! Bounded, deterministic conservative Erolate title matching.
use serde::Serialize;
use std::collections::BTreeMap;
use unicode_normalization::UnicodeNormalization;

const MAX_TITLE: usize = 192;
const MAX_PAIRS: usize = 250_000;
const CELL_BUDGET: usize = 50_000_000;

#[derive(Debug, PartialEq, Serialize)]
pub struct Proposal {
    pub project_id: i64,
    pub erolate_book_id: i64,
    pub confidence: f64,
}

struct Title {
    id: i64,
    chars: Vec<char>,
    sorted: Vec<char>,
}

fn normalized(title: &str) -> Vec<char> {
    let lower: String = title.nfkc().flat_map(char::to_lowercase).collect();
    let lower = lower.replace('ё', "е").replace('ß', "ss").replace('ς', "σ");
    let words: String = lower
        .chars()
        .map(|ch| {
            if ch.is_alphanumeric() || ch == '_' {
                ch
            } else {
                ' '
            }
        })
        .collect();
    words
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .collect()
}

fn prepare(rows: &[(i64, String)]) -> Result<Vec<Title>, &'static str> {
    let mut titles = Vec::new();
    for (id, text) in rows {
        let chars = normalized(text);
        if *id <= 0 || chars.len() > MAX_TITLE {
            return Err("unsupported Erolate title length or identity; manual review required");
        }
        let mut sorted = chars.clone();
        sorted.sort_unstable();
        titles.push(Title {
            id: *id,
            chars,
            sorted,
        });
    }
    Ok(titles)
}

fn overlap(a: &[char], b: &[char]) -> usize {
    let (mut i, mut j, mut count) = (0, 0, 0);
    while i < a.len() && j < b.len() {
        match a[i].cmp(&b[j]) {
            std::cmp::Ordering::Less => i += 1,
            std::cmp::Ordering::Greater => j += 1,
            std::cmp::Ordering::Equal => {
                i += 1;
                j += 1;
                count += 1;
            }
        }
    }
    count
}

// Same longest-contiguous-block ordering as SequenceMatcher for short titles:
// earliest left start, then earliest right start. No autojunk below 200 chars.
fn longest(
    a: &[char],
    b: &[char],
    budget: &mut usize,
) -> Result<(usize, usize, usize), &'static str> {
    *budget = budget
        .checked_sub(a.len() * b.len())
        .ok_or("Erolate matching work budget exceeded")?;
    let mut row = vec![0; b.len() + 1];
    let (mut start_a, mut start_b, mut length) = (0, 0, 0);
    for (i, left) in a.iter().enumerate() {
        let mut previous = 0;
        for (j, right) in b.iter().enumerate() {
            let old = row[j + 1];
            let n = if left == right { previous + 1 } else { 0 };
            row[j + 1] = n;
            previous = old;
            if n > length {
                (start_a, start_b, length) = (i + 1 - n, j + 1 - n, n);
            }
        }
    }
    Ok((start_a, start_b, length))
}

fn matching_count(a: &[char], b: &[char], budget: &mut usize) -> Result<usize, &'static str> {
    let mut work = vec![(a, b)];
    let mut count = 0;
    while let Some((a, b)) = work.pop() {
        if a.is_empty() || b.is_empty() {
            continue;
        }
        let (i, j, n) = longest(a, b, budget)?;
        if n == 0 {
            continue;
        }
        count += n;
        work.push((&a[..i], &b[..j]));
        work.push((&a[i + n..], &b[j + n..]));
    }
    Ok(count)
}

fn similarity(a: &Title, b: &Title, budget: &mut usize) -> Result<f64, &'static str> {
    let total = a.chars.len() + b.chars.len();
    if total == 0 {
        return Ok(0.0);
    }
    if a.chars == b.chars {
        return Ok(1.0);
    }
    // Below 0.84 a competitor cannot block any accepted score >= 0.93.
    let upper = 2.0 * overlap(&a.sorted, &b.sorted) as f64 / total as f64;
    if upper < 0.84 {
        return Ok(0.0);
    }
    Ok(2.0 * matching_count(&a.chars, &b.chars, budget)? as f64 / total as f64)
}

fn candidate(
    local: &Title,
    remote: &[Title],
    budget: &mut usize,
) -> Result<Option<Proposal>, &'static str> {
    if local.chars.len() < 4 {
        return Ok(None);
    }
    let (mut best, mut second, mut id) = (0.0_f64, 0.0_f64, 0);
    for other in remote {
        let score = similarity(local, other, budget)?;
        if score > best {
            (second, best, id) = (best, score, other.id);
        } else {
            second = second.max(score);
        }
    }
    if best < 0.93 || second >= best - 0.09 {
        return Ok(None);
    }
    Ok(Some(Proposal {
        project_id: local.id,
        erolate_book_id: id,
        confidence: (best * 1000.0).round() / 1000.0,
    }))
}

/// Inputs contain only unpaired projects and available active, nonexcluded books.
/// Refuse the entire plan on budget exhaustion; never persist a partial plan.
pub fn propose(
    local: &[(i64, String)],
    remote: &[(i64, String)],
) -> Result<Vec<Proposal>, &'static str> {
    if local.len().saturating_mul(remote.len()) > MAX_PAIRS {
        return Err("Erolate matching pair budget exceeded; manual review required");
    }
    let local = prepare(local)?;
    let remote = prepare(remote)?;
    let mut budget = CELL_BUDGET;
    let mut result = Vec::new();
    let mut counts = BTreeMap::new();
    for row in &local {
        if let Some(pair) = candidate(row, &remote, &mut budget)? {
            *counts.entry(pair.erolate_book_id).or_insert(0) += 1;
            result.push(pair);
        }
    }
    result.retain(|pair| counts[&pair.erolate_book_id] == 1);
    result.sort_by_key(|pair| pair.project_id);
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn titles(rows: &[(i64, &str)]) -> Vec<(i64, String)> {
        rows.iter()
            .map(|(id, text)| (*id, (*text).into()))
            .collect()
    }

    #[test]
    fn exact_normalized_and_high_confidence() {
        let local = titles(&[(1, "Ёж — в лесу"), (2, "A long and unique fantasy title")]);
        let remote = titles(&[
            (9, "ёж в  лесу"),
            (10, "A long and unique fantasy titLe!"),
            (11, "other"),
        ]);
        let result = propose(&local, &remote).unwrap();
        assert_eq!(result.len(), 2);
        assert_eq!(result[0].erolate_book_id, 9);
        assert_eq!(result[1].confidence, 1.0);
        let remote = titles(&[(10, "A long and unique fantasy tytle")]);
        assert_eq!(propose(&local, &remote).unwrap()[0].confidence, 0.968);
    }

    #[test]
    fn ambiguous_and_competing_titles_are_not_guessed() {
        let local = titles(&[(1, "The long exact title of a novel")]);
        let remote = titles(&[
            (9, "The long exact title of a novel"),
            (10, "The long exact title of a noveL 2"),
        ]);
        assert!(propose(&local, &remote).unwrap().is_empty());
        let local = titles(&[(1, "Same novel"), (2, "Same novel")]);
        let remote = titles(&[(9, "Same novel")]);
        assert!(propose(&local, &remote).unwrap().is_empty());
        assert!(propose(&titles(&[(1, "AB")]), &titles(&[(9, "AB")]))
            .unwrap()
            .is_empty());
    }

    #[test]
    fn oversized_title_is_not_silently_removed() {
        assert!(propose(&[(1, "a".repeat(193))], &titles(&[(9, "book")])).is_err());
    }
}
