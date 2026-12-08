//! Shared immutable code-point splitting; original Python separator priority.
use crate::book_text::Result;

/// Exact Python Unicode-code-point split including its separator priority
/// and hard length bound. Every code point remains in its original order.
pub fn split(text: &str, cap: usize) -> Result<Vec<String>> {
    if cap == 0 {
        return Err("max_chars must be positive".into());
    }
    let chars = text.chars().collect::<Vec<_>>();
    if chars.len() <= cap {
        return Ok(vec![text.to_owned()]);
    }
    let separators = [
        "\n\n", ". ", "! ", "? ", "… ", "。", "！", "？", "; ", ", ", " ",
    ]
    .map(|s| s.chars().collect::<Vec<_>>());
    let mut start = 0;
    let mut out = Vec::new();
    while chars.len() - start > cap {
        let min = start + (cap / 2).max(1);
        let max = start + cap;
        let search_end = (max + 1).min(chars.len());
        let mut boundary = 0;
        for sep in &separators {
            if search_end < sep.len() || min > search_end - sep.len() {
                continue;
            }
            if let Some(pos) = (min..=search_end - sep.len())
                .rev()
                .find(|&i| chars[i..i + sep.len()] == sep[..])
            {
                let candidate = pos + sep.len();
                if candidate <= max {
                    boundary = boundary.max(candidate);
                }
            }
        }
        if boundary <= start {
            boundary = max;
        }
        out.push(chars[start..boundary].iter().collect());
        start = boundary;
    }
    out.push(chars[start..].iter().collect());
    Ok(out)
}
