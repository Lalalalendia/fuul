//! Original validate_translation_completeness; no publication side effects.
use crate::{book_text::trim, html_dom::Fragment};
use std::collections::HashSet;

mod markers;
use markers::{parse, repair, Envelope};

fn visible(fragment: &str) -> String {
    Fragment::new(fragment).text(0, "")
}

fn target_meaningful(c: char) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, 'А'..='Я' | 'а'..='я' | 'Ё' | 'ё')
}

fn source_meaningful(c: char) -> bool {
    target_meaningful(c)
        || matches!(
            c,
            '\u{3400}'..='\u{4dbf}'
                | '\u{4e00}'..='\u{9fff}'
                | '\u{f900}'..='\u{faff}'
                | '\u{3040}'..='\u{30ff}'
                | '\u{ac00}'..='\u{d7af}'
                | '\u{20000}'..='\u{2fa1f}'
        )
}

fn failure(reason: impl Into<String>) -> (bool, String) {
    (false, reason.into())
}

fn different_order(expected: &[Envelope], actual: &[Envelope]) -> String {
    let ids = |rows: &[Envelope]| rows.iter().map(|row| row.id).collect::<HashSet<_>>();
    let missing = ids(expected);
    let unexpected = ids(actual);
    let describe = |rows: &[Envelope], other: &HashSet<u64>| {
        rows.iter()
            .filter(|row| !other.contains(&row.id))
            .take(8)
            .map(|row| format!("{:06}", row.id))
            .collect::<Vec<_>>()
            .join(", ")
    };
    let absent = describe(expected, &unexpected);
    if !absent.is_empty() {
        return format!("отсутствуют TSEG-сегменты: {absent}");
    }
    let extra = describe(actual, &missing);
    if !extra.is_empty() {
        return format!("обнаружены неожиданные TSEG-сегменты: {extra}");
    }
    "нарушен порядок TSEG-сегментов".into()
}

fn lengths(expected: &[Envelope], actual: &[Envelope]) -> (bool, String) {
    let mut source_total = 0usize;
    let mut translated_total = 0usize;
    for (source, target) in expected.iter().zip(actual) {
        let s = visible(&source.fragment);
        let t = visible(&target.fragment);
        let sl = s.chars().count();
        let tl = t.chars().count();
        source_total += sl;
        translated_total += tl;
        if !trim(&s).is_empty()
            && (trim(&t).is_empty()
                || (s.chars().any(source_meaningful) && !t.chars().any(target_meaningful)))
        {
            return failure(format!(
                "TSEG_{:06} не содержит смыслового переведенного текста",
                source.id
            ));
        }
        if sl >= 160 && (tl as f64) < (sl as f64) * 0.15 {
            return failure(format!(
                "TSEG_{:06} аномально короткий ({tl}/{sl})",
                source.id
            ));
        }
    }
    if source_total >= 500 && (translated_total as f64) < (source_total as f64) * 0.35 {
        return failure(format!(
            "перевод аномально короткий ({translated_total}/{source_total}, меньше 35%)"
        ));
    }
    (true, "OK".into())
}

/// Completeness alone never implies semantic quality, provenance or acceptance.
pub fn validate_completeness(marked_source: &str, translated_html: &str) -> (bool, String) {
    let Some(expected) = parse(marked_source, true) else {
        return failure("некорректный числовой TSEG исходника");
    };
    if expected.is_empty() {
        return (true, "OK".into());
    }
    let Some(mut actual) = parse(translated_html, false) else {
        return failure("неоднозначное повреждение порядка TSEG-сегментов");
    };
    if actual.is_empty() {
        return failure(format!(
            "утрачены все TSEG-маркеры ({} ожидается)",
            expected.len()
        ));
    }
    let repaired = repair(&expected, &mut actual);
    if actual
        .iter()
        .map(|row| row.id)
        .collect::<HashSet<_>>()
        .len()
        != actual.len()
    {
        return failure("обнаружены повторяющиеся TSEG-маркеры");
    }
    if !repaired {
        return failure("неоднозначное повреждение порядка TSEG-сегментов");
    }
    if !expected
        .iter()
        .map(|r| r.id)
        .eq(actual.iter().map(|r| r.id))
    {
        return failure(different_order(&expected, &actual));
    }
    lengths(&expected, &actual)
}

/// Canonical target marker IDs are derived only from a complete, validated
/// sequence. The repair report is retained for alignment-edge metadata.
pub(super) fn canonicalize(
    source: &str,
    target: &str,
) -> crate::book_text::Result<(String, serde_json::Value)> {
    let (ok, reason) = validate_completeness(source, target);
    if !ok {
        return Err(reason.into());
    }
    markers::canonicalize(source, target).ok_or_else(|| "batch provenance marker mismatch".into())
}
