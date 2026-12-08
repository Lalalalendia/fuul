//! SOURCE-001: conservative order policy over already-extracted chapter numbers.
//! Title parsing and persistence belong to separate layers.

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ChapterEntry {
    pub title_number: Option<i64>,
    pub chapter_index: Option<i64>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ChapterSequenceAnalysis {
    pub parsed_count: usize,
    pub total_count: usize,
    pub numbers: Vec<i64>,
    pub is_strictly_increasing: bool,
    pub is_unique: bool,
    pub is_contiguous: bool,
    pub has_high_confidence_order_violation: bool,
    pub safe_reorder: bool,
}

pub fn analyze_numbered_chapter_sequence(entries: &[ChapterEntry]) -> ChapterSequenceAnalysis {
    let numbers: Vec<i64> = entries
        .iter()
        .map(|e| e.title_number.filter(|n| *n > 0).unwrap_or(-1))
        .collect();
    let parsed: Vec<i64> = numbers.iter().copied().filter(|n| *n > 0).collect();
    let parsed_count = parsed.len();
    let increasing = parsed.windows(2).all(|p| p[0] < p[1]);
    let mut sorted = parsed;
    sorted.sort_unstable();
    let unique = sorted.windows(2).all(|p| p[0] != p[1]);
    // Equivalent to comparing with the complete integer range, without allocating
    // memory proportional to the gap between the smallest and largest number.
    let contiguous =
        !sorted.is_empty() && sorted.windows(2).all(|p| p[0].checked_add(1) == Some(p[1]));
    let high_confidence =
        entries.len() >= 2 && parsed_count == entries.len() && unique && !increasing;
    let safe_reorder = entries.len() >= 3 && high_confidence && contiguous;
    ChapterSequenceAnalysis {
        parsed_count,
        total_count: entries.len(),
        numbers,
        is_strictly_increasing: increasing,
        is_unique: unique,
        is_contiguous: contiguous,
        has_high_confidence_order_violation: high_confidence,
        safe_reorder,
    }
}

/// Return zero-based positions into the original rows. Never reconstruct chapter payloads.
pub fn canonical_indices(entries: &[ChapterEntry]) -> (Vec<usize>, ChapterSequenceAnalysis) {
    let analysis = analyze_numbered_chapter_sequence(entries);
    let mut indices: Vec<usize> = (0..entries.len()).collect();
    if analysis.safe_reorder {
        indices.sort_by_key(|i| analysis.numbers[*i]);
    }
    (indices, analysis)
}

/// Preserve the original preflight decision and diagnostic, including the eight-pair cap.
pub fn source_sequence_error(entries: &[ChapterEntry]) -> String {
    if !analyze_numbered_chapter_sequence(entries).has_high_confidence_order_violation {
        return String::new();
    }
    let mut pairs = Vec::new();
    for (position, entry) in entries.iter().enumerate() {
        let index = entry
            .chapter_index
            .filter(|i| *i != 0)
            .unwrap_or((position + 1) as i64);
        if let Some(number) = entry.title_number {
            if number != index {
                pairs.push(format!("#{index}->глава {number}"));
            }
        }
        if pairs.len() >= 8 {
            break;
        }
    }
    let sample = if pairs.is_empty() {
        "нарушен числовой порядок заголовков".to_owned()
    } else {
        pairs.join(", ")
    };
    format!("Нарушен порядок source-глав: обнаружена перестановка уникальных числовых заголовков ({sample}). Перевод остановлен до исправления TOC/source order.")
}

#[cfg(test)]
mod tests {
    use super::*;
    fn rows(numbers: &[Option<i64>]) -> Vec<ChapterEntry> {
        numbers
            .iter()
            .map(|n| ChapterEntry {
                title_number: *n,
                chapter_index: None,
            })
            .collect()
    }
    fn numbered(numbers: &[i64]) -> Vec<ChapterEntry> {
        rows(&numbers.iter().copied().map(Some).collect::<Vec<_>>())
    }
    #[test]
    fn contiguous_permutation_returns_original_positions() {
        let rows = numbered(&[53, 54, 55, 56, 57, 58, 61, 62, 63, 64, 59, 60, 65]);
        let (order, a) = canonical_indices(&rows);
        assert!(a.safe_reorder && a.has_high_confidence_order_violation);
        assert_eq!(order, vec![0, 1, 2, 3, 4, 5, 10, 11, 6, 7, 8, 9, 12]);
        assert!(!source_sequence_error(&rows).is_empty());
    }
    #[test]
    fn gapped_inversion_blocks_without_reorder() {
        let rows = numbered(&[1, 4, 2]);
        let (order, a) = canonical_indices(&rows);
        assert_eq!(order, vec![0, 1, 2]);
        assert!(a.has_high_confidence_order_violation && !a.safe_reorder && !a.is_contiguous);
    }
    #[test]
    fn two_rows_inversion_blocks_without_reorder() {
        let rows = numbered(&[2, 1]);
        let (order, a) = canonical_indices(&rows);
        assert_eq!(order, vec![0, 1]);
        assert!(a.has_high_confidence_order_violation && !a.safe_reorder && a.is_contiguous);
    }
    #[test]
    fn ambiguous_sequences_are_never_blocked_or_reordered() {
        for rows in [
            numbered(&[1, 2, 1, 2]),
            rows(&[Some(2), None, Some(1)]),
            numbered(&[2, 0, 1]),
            numbered(&[2, -1, 1]),
        ] {
            let (order, a) = canonical_indices(&rows);
            assert_eq!(order, (0..rows.len()).collect::<Vec<_>>());
            assert!(!a.safe_reorder && !a.has_high_confidence_order_violation);
            assert_eq!(source_sequence_error(&rows), "");
        }
    }
    #[test]
    fn empty_single_and_duplicate_flags_match_contract() {
        let a = analyze_numbered_chapter_sequence(&[]);
        assert!(a.is_unique && a.is_strictly_increasing && !a.is_contiguous);
        let a = analyze_numbered_chapter_sequence(&numbered(&[4]));
        assert!(a.is_unique && a.is_strictly_increasing && a.is_contiguous && !a.safe_reorder);
        let a = analyze_numbered_chapter_sequence(&numbered(&[1, 1, 2]));
        assert!(!a.is_unique && !a.is_strictly_increasing && !a.is_contiguous);
    }
    #[test]
    fn error_uses_explicit_indexes_fallback_and_caps_sample() {
        let mut rows = numbered(&(1..=12).rev().collect::<Vec<_>>());
        rows[0].chapter_index = Some(-7);
        rows[1].chapter_index = Some(0);
        let message = source_sequence_error(&rows);
        assert!(message.contains("#-7->глава 12, #2->глава 11"));
        assert_eq!(message.matches("->глава ").count(), 8);
        for row in &mut rows {
            row.chapter_index = row.title_number;
        }
        assert!(source_sequence_error(&rows).contains("(нарушен числовой порядок заголовков)"));
    }
    #[test]
    fn large_gaps_do_not_allocate_the_missing_range() {
        let a = analyze_numbered_chapter_sequence(&numbered(&[i64::MAX, 1, 3]));
        assert!(a.has_high_confidence_order_violation && !a.safe_reorder);
    }
}
