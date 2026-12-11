//! Safe contiguous segments of ready, unreserved chapters.
use crate::book_text::Result;
use std::collections::BTreeSet;

fn positive(values: &[i64]) -> BTreeSet<i64> {
    values.iter().copied().filter(|n| *n > 0).collect()
}

fn contiguous(first: i64, last: i64) -> String {
    if first == last {
        first.to_string()
    } else {
        format!("{first}–{last}")
    }
}

pub fn compact_chapter_ranges(values: &[i64]) -> String {
    let mut iter = positive(values).into_iter();
    let Some(mut first) = iter.next() else {
        return "—".into();
    };
    let mut last = first;
    let mut ranges = Vec::new();
    for current in iter {
        if last.checked_add(1) != Some(current) {
            ranges.push(contiguous(first, last));
            first = current;
        }
        last = current;
    }
    ranges.push(contiguous(first, last));
    ranges.join(", ")
}

pub fn next_unplanned_chapter_run(values: &[i64]) -> Result<(i64, i64, usize)> {
    let sorted = positive(values);
    let mut iter = sorted.iter().copied();
    let first = iter.next().ok_or("no free ready chapters")?;
    let mut last = first;
    let mut count = 1;
    for current in iter {
        if last.checked_add(1) != Some(current) {
            break;
        }
        last = current;
        count += 1;
    }
    Ok((first, last, sorted.len() - count))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ranges_deduplicate_and_stop_at_gaps_without_overflow() {
        assert_eq!(
            compact_chapter_ranges(&[4, 3, 1, 9, 10, 10]),
            "1, 3–4, 9–10"
        );
        assert_eq!(compact_chapter_ranges(&[0, -1]), "—");
        assert_eq!(
            next_unplanned_chapter_run(&[9, 1, 3, 2, 1]).unwrap(),
            (1, 3, 1)
        );
        assert_eq!(
            next_unplanned_chapter_run(&[i64::MAX]).unwrap(),
            (i64::MAX, i64::MAX, 0)
        );
        assert!(next_unplanned_chapter_run(&[]).is_err());
    }
}
