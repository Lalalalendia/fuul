//! Test-only wire adapter; all policy lives in fuul-source-core.
use fuul_source_core::chapter_order::{canonical_indices, source_sequence_error, ChapterEntry};
use std::io::{self, BufRead};

fn number(s: &str) -> Result<Option<i64>, Box<dyn std::error::Error>> {
    if s == "_" {
        Ok(None)
    } else {
        Ok(Some(s.parse()?))
    }
}
fn join<T: ToString>(values: &[T]) -> String {
    values
        .iter()
        .map(ToString::to_string)
        .collect::<Vec<_>>()
        .join(",")
}
fn main() -> Result<(), Box<dyn std::error::Error>> {
    for line in io::stdin().lock().lines() {
        let line = line?;
        let mut entries = Vec::new();
        if !line.is_empty() {
            for part in line.split(';') {
                let (title, index) = part.split_once(',').ok_or("missing index")?;
                entries.push(ChapterEntry {
                    title_number: number(title)?,
                    chapter_index: number(index)?,
                });
            }
        }
        let (positions, a) = canonical_indices(&entries);
        let flags = [
            a.is_strictly_increasing,
            a.is_unique,
            a.is_contiguous,
            a.has_high_confidence_order_violation,
            a.safe_reorder,
        ];
        let flags = flags
            .iter()
            .map(|flag| if *flag { '1' } else { '0' })
            .collect::<String>();
        let error = source_sequence_error(&entries)
            .as_bytes()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<Vec<_>>()
            .join("");
        println!(
            "{}\t{}\t{}\t{}\t{}\t{}",
            a.parsed_count,
            a.total_count,
            join(&a.numbers),
            flags,
            join(&positions),
            error
        );
    }
    Ok(())
}
