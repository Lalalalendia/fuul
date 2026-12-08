//! Unicode 15.1 default casefold. Never fold literal source evidence.
use std::{collections::HashMap, sync::OnceLock};
use unicode_normalization::UnicodeNormalization;
pub(crate) fn casefold(s: &str) -> String {
    static MAP: OnceLock<HashMap<char, String>> = OnceLock::new();
    let map = MAP.get_or_init(|| {
        include_str!("../data/casefold-15.1.txt")
            .lines()
            .filter_map(|line| {
                if line.starts_with('#') {
                    return None;
                }
                let (from, to) = line.split_once('\t')?;
                let source = char::from_u32(u32::from_str_radix(from, 16).ok()?)?;
                let target = to
                    .split_whitespace()
                    .map(|n| char::from_u32(u32::from_str_radix(n, 16).ok()?))
                    .collect::<Option<String>>()?;
                Some((source, target))
            })
            .collect()
    });
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        if let Some(v) = map.get(&c) {
            out.push_str(v);
        } else {
            out.push(c);
        }
    }
    out
}
pub(crate) fn nfkc(s: &str) -> String {
    s.nfkc().collect()
}
pub(crate) fn normalize_key(s: &str) -> String {
    casefold(&nfkc(crate::text_whitespace::trim(s)))
}
pub(crate) fn is_word(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}
pub(crate) fn is_cjk(c: char) -> bool {
    matches!(c,'\u{3400}'..='\u{4dbf}'|'\u{4e00}'..='\u{9fff}'|'\u{f900}'..='\u{faff}'|'\u{20000}'..='\u{2fa1f}'|'\u{3040}'..='\u{30ff}'|'\u{ac00}'..='\u{d7a3}')
}
