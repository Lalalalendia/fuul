//! Original ResponseParser boundary sequence: duplicates, reorder and
//! unexpected indices invalidate the entire reply. Missing boundaries
//! are allowed, but never assign a block without both adjacent markers.
use crate::{
    book_text::{trim, Result},
    emergency_chunk::body_with_tags,
};
use regex::Regex;
use std::{
    collections::{BTreeMap, HashSet},
    sync::OnceLock,
};

fn marker() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"<!--\s*(\d+)\s*-->").unwrap())
}

pub(super) fn has_marker(text: &str) -> bool {
    marker().is_match(text)
}

pub fn validate_sequence(text: &str, last: usize) -> (bool, String) {
    let ids = marker()
        .captures_iter(text)
        .map(|m| m[1].parse::<usize>())
        .collect::<std::result::Result<Vec<_>, _>>();
    let Ok(ids) = ids else {
        return (false, "обнаружен неожиданный номер маркера".into());
    };
    let reason = if ids.iter().collect::<HashSet<_>>().len() != ids.len() {
        "обнаружены повторяющиеся маркеры"
    } else if ids.windows(2).any(|p| p[0] > p[1]) {
        "нарушен порядок маркеров"
    } else if ids.iter().any(|id| *id > last) {
        "обнаружен неожиданный номер маркера"
    } else {
        ""
    };
    (reason.is_empty(), reason.to_owned())
}

/// Original clean_html_content: remove only the outer Markdown wrapper.
pub(crate) fn clean(raw: &str, html: bool) -> String {
    static OPEN: OnceLock<Regex> = OnceLock::new();
    let open = OPEN.get_or_init(|| Regex::new(r"```(?:json|html|xml|xhtml)?\s*\n?").unwrap());
    let text = trim(raw);
    let Some(first) = text.find("```") else {
        return if html {
            body_with_tags(text).to_owned()
        } else {
            text.to_owned()
        };
    };
    let last = text.rfind("```").expect("first marker");
    let start = open.find(text).map_or(first + 3, |m| m.end());
    let payload = if html && text.find('<').is_some_and(|i| i < first) {
        text
    } else if first != last {
        if start > last {
            ""
        } else {
            &text[start..last]
        }
    } else if text[..first].chars().count() * 2 < text.chars().count() {
        &text[start..]
    } else {
        &text[..first]
    };
    let payload = trim(payload);
    if html {
        body_with_tags(payload).to_owned()
    } else {
        payload.to_owned()
    }
}

/// Input is the original raw provider response. Output preserves order,
/// None for a missing boundary or empty body. Invalid global sequence
/// returns Err; no chapter from that response may be accepted.
pub fn extract(raw: &str, chapters: usize) -> Result<Vec<Option<String>>> {
    if chapters == 0 {
        return Err("empty batch response scope".into());
    }
    let text = clean(raw, false);
    let (valid, reason) = validate_sequence(&text, chapters);
    if !valid {
        return Err(reason.into());
    }
    let mut ranges = BTreeMap::new();
    for cap in marker().captures_iter(&text) {
        let m = cap.get(0).expect("entire match");
        ranges.insert(cap[1].parse::<usize>()?, (m.start(), m.end()));
    }
    Ok((0..chapters)
        .map(|i| {
            let (_, start) = ranges.get(&i)?;
            let (end, _) = ranges.get(&(i + 1))?;
            let body = clean(&text[*start..*end], true);
            (!body.is_empty()).then_some(body)
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use super::extract;
    #[test]
    fn missing_boundaries_are_local_and_invalid_sequence_is_global() {
        assert_eq!(
            extract("<!-- 0 -->A<!-- 1 -->B<!-- 3 -->", 3).unwrap(),
            vec![Some("A".into()), None, None]
        );
        assert!(extract("<!-- 0 -->A<!-- 0 -->B<!-- 2 -->", 2).is_err());
        assert!(extract("<!-- 1 -->A<!-- 0 -->B<!-- 2 -->", 2).is_err());
        assert!(extract("<!-- 0 -->A<!-- 1 -->B<!-- 9 -->", 2).is_err());
        assert_eq!(
            extract(
                "```html\n<!-- 0 --><html><body>A</body></html><!-- 1 -->\n```",
                1
            )
            .unwrap(),
            vec![Some("<body>A</body>".into())]
        );
    }
}
