//! Port of the original final publication policy, separate from QC advisory
//! results. Never call publication automatically merely because this gate passes.
use crate::{
    book_text::{py_space, trim, Result},
    publish_text::snapshot_dom,
    source_snapshot::{self as s, BOILERPLATE, NEXT},
};
use regex::Regex;
use std::sync::OnceLock;
fn marker() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)(?:<!--\s*)?(?:TSEG_\d{1,12}|TSRC_[0-9a-fA-F]{6,64})(?:\s*-->)?").unwrap()
    })
}
/// Equivalent to Python (?<![\w-]) boundary without lookbehind.
fn marker_ranges(html: &str) -> Vec<std::ops::Range<usize>> {
    let mut ranges = Vec::new();
    let mut cursor = 0;
    while let Some(m) = marker().find_at(html, cursor) {
        if html[..m.start()]
            .chars()
            .next_back()
            .is_some_and(|c| c.is_alphanumeric() || c == '_' || c == '-')
        {
            cursor = m.start() + html[m.start()..].chars().next().unwrap().len_utf8();
            continue;
        }
        ranges.push(m.range());
        cursor = m.end();
    }
    ranges
}
pub fn strip_markers(html: &str) -> String {
    let mut out = String::new();
    let mut cursor = 0;
    for r in marker_ranges(html) {
        out.push_str(&html[cursor..r.start]);
        cursor = r.end;
    }
    out.push_str(&html[cursor..]);
    out
}
pub fn validate(source: &str, translated: &str, path: &str) -> (bool, String) {
    let mut reasons = Vec::new();
    if !marker_ranges(translated).is_empty() {
        reasons.push("SERVICE_MARKER_LEAK");
    }
    let title = snapshot_dom(source).0;
    let decisions = s::classify_nodes(translated, path, &title, "");
    if decisions.iter().any(|d| d["unit_kind"] == BOILERPLATE) {
        reasons.push("SOURCE_NOISE_LEAK");
    }
    if decisions.iter().any(|d| d["unit_kind"] == NEXT) {
        reasons.push("NEXT_CHAPTER_BOUNDARY_LEAK");
    }
    (
        reasons.is_empty(),
        if reasons.is_empty() {
            "OK".into()
        } else {
            reasons.join("; ")
        },
    )
}
pub fn repair_quoted_boundary(html: &str) -> String {
    static P: OnceLock<(Regex, Regex, Regex, Regex, Regex)> = OnceLock::new();
    let (paragraph, tags, quoted, lower, period) = P.get_or_init(|| {
        (
            Regex::new(r"(?is)(<p\b[^>]*>)(.*?)(</p>)").unwrap(),
            Regex::new(r"<[^>]+>").unwrap(),
            Regex::new(r"«[^»\n]{1,200}\.»\s*$").unwrap(),
            Regex::new(r#"^[\s«„"“‹‘(\[]*[а-яёa-z]"#).unwrap(),
            Regex::new(r"(?i)\.(\s*»(?:\s|</(?:span|em|strong|b|i|a|u|s|code)>)*\s*$)").unwrap(),
        )
    });
    let paragraphs = paragraph.captures_iter(html).collect::<Vec<_>>();
    let visible = |s: &str| {
        tags.replace_all(s, "")
            .split(py_space)
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join(" ")
    };
    let mut fixes = std::collections::HashMap::new();
    for (i, pair) in paragraphs.windows(2).enumerate() {
        let (a, b) = (&pair[0], &pair[1]);
        if !trim(&html[a.get(0).unwrap().end()..b.get(0).unwrap().start()]).is_empty() {
            continue;
        }
        if !quoted.is_match(&visible(&a[2])) || !lower.is_match(&visible(&b[2])) {
            continue;
        }
        let fixed = period.replacen(&a[2], 1, "$1").into_owned();
        if fixed != a[2] {
            fixes.insert(i, fixed);
        }
    }
    if fixes.is_empty() {
        return html.to_owned();
    }
    let mut out = String::new();
    let mut cursor = 0;
    let mut i = 0;
    while i < paragraphs.len() {
        let first = &paragraphs[i];
        let a = first.get(0).unwrap();
        out.push_str(&html[cursor..a.start()]);
        out.push_str(&first[1]);
        let mut inner = fixes
            .get(&i)
            .cloned()
            .unwrap_or_else(|| first[2].to_owned());
        while fixes.contains_key(&i) && i + 1 < paragraphs.len() {
            let next = &paragraphs[i + 1];
            if !trim(&html[paragraphs[i].get(0).unwrap().end()..next.get(0).unwrap().start()])
                .is_empty()
            {
                break;
            }
            inner = format!(
                "{} {}",
                inner.trim_end_matches(py_space),
                next[2].trim_start_matches(py_space)
            );
            i += 1;
        }
        let last = &paragraphs[i];
        out.push_str(&inner);
        out.push_str(&last[3]);
        cursor = last.get(0).unwrap().end();
        i += 1;
    }
    out.push_str(&html[cursor..]);
    out
}
pub fn finalize(source: &str, translated: &str, path: &str) -> Result<String> {
    let title = snapshot_dom(source).0;
    let (cleaned, _) = s::strip_noise(&strip_markers(translated), path, &title, "");
    let cleaned = repair_quoted_boundary(&cleaned);
    let (ok, reason) = validate(source, &cleaned, path);
    if !ok {
        return Err(format!("Publication gate: {reason}").into());
    }
    Ok(cleaned)
}
