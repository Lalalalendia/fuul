//! Historical non-stream prefix salvage. This is diagnostic/recovery text,
//! never proof of complete translation. Preserve the local thought-tail rule.
use regex::Regex;
use std::sync::OnceLock;

fn decode_prefix(fragment: &str) -> (String, usize) {
    let mut chars = fragment.chars();
    let mut units = Vec::<u16>::new();
    let mut count = 0;
    while let Some(c) = chars.next() {
        if c == '"' {
            break;
        }
        if c != '\\' {
            units.extend_from_slice(c.encode_utf16(&mut [0u16; 2]));
            count += 1;
            continue;
        }
        let Some(escaped) = chars.next() else {
            break;
        };
        if escaped == 'u' {
            let digits: String = chars.by_ref().take(4).collect();
            if digits.len() != 4 || !digits.bytes().all(|b| b.is_ascii_hexdigit()) {
                break;
            }
            if let Ok(unit) = u16::from_str_radix(&digits, 16) {
                units.push(unit);
                count += 1;
            }
        } else {
            let value = match escaped {
                'b' => '\u{0008}',
                'f' => '\u{000c}',
                'n' => '\n',
                'r' => '\r',
                't' => '\t',
                other => other,
            };
            units.extend_from_slice(value.encode_utf16(&mut [0u16; 2]));
            count += 1;
        }
    }
    // Rust strings cannot contain isolated UTF-16 surrogates. Preserve valid
    // pairs and replace isolated surrogates rather than emitting invalid UTF-8.
    (String::from_utf16_lossy(&units), count)
}

pub(crate) fn extract(raw: &str) -> String {
    static TEXT: OnceLock<Regex> = OnceLock::new();
    static THOUGHT: OnceLock<Regex> = OnceLock::new();
    let text = TEXT.get_or_init(|| Regex::new(r#""text"\s*:\s*""#).unwrap());
    let thought = THOUGHT.get_or_init(|| Regex::new(r#"(?i)"thought"\s*:\s*true"#).unwrap());
    let mut result = String::new();
    for field in text.find_iter(raw) {
        let after = &raw[field.end()..];
        let (decoded, count) = decode_prefix(after);
        if decoded.is_empty() {
            continue;
        }
        let limit = (count + 120).max(300);
        let end = after
            .char_indices()
            .nth(limit)
            .map(|(i, _)| i)
            .unwrap_or(after.len());
        if !thought.is_match(&after[..end]) {
            result.push_str(&decoded);
        }
    }
    result
}
