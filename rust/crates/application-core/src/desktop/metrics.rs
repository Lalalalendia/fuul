//! Shared numeric presentation keys for the original main table.
use chrono::{DateTime, NaiveDate, NaiveDateTime};
use serde_json::Value;

pub(super) fn id(row: &Value) -> i64 {
    row["id"].as_i64().unwrap_or(0)
}

pub(super) fn translating(row: &Value) -> bool {
    let field = |key: &str| row[key].as_str().unwrap_or("").trim().to_ascii_lowercase();
    field("stage") == "translator"
        && matches!(
            field("status").as_str(),
            "translation_preparing"
                | "glossary_preparing"
                | "glossary_running"
                | "translation_running"
        )
}

pub(super) fn number(row: &Value, key: &str) -> i64 {
    row[key].as_i64().unwrap_or(0).max(0)
}

fn date_time(value: &str) -> Option<NaiveDateTime> {
    let value = value.trim();
    DateTime::parse_from_rfc3339(value)
        .ok()
        .map(|date| date.naive_local())
        .or_else(|| {
            [
                "%Y-%m-%dT%H:%M:%S%.f",
                "%Y-%m-%d %H:%M:%S%.f",
                "%Y-%m-%dT%H:%M",
                "%Y-%m-%d %H:%M",
                "%Y%m%dT%H%M%S",
            ]
            .into_iter()
            .find_map(|format| NaiveDateTime::parse_from_str(value, format).ok())
        })
        .or_else(|| {
            ["%Y-%m-%d", "%Y%m%d", "%G-W%V-%u"]
                .into_iter()
                .find_map(|format| NaiveDate::parse_from_str(value, format).ok())
                .and_then(|date| date.and_hms_opt(0, 0, 0))
        })
}

fn percent(part: i64, total: i64) -> i64 {
    if total == 0 {
        return 0;
    }
    // Same ties-to-even rounding for ordinary Python chapter counts.
    let numerator = i128::from(part.min(total)) * 100;
    let denominator = i128::from(total);
    let (whole, rem) = (numerator / denominator, numerator % denominator);
    let increment = rem * 2 > denominator || (rem * 2 == denominator && whole % 2 == 1);
    (whole + i128::from(increment)) as i64
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct ProjectMetrics {
    pub source: i64,
    pub published: i64,
    pub translated: i64,
    pub translated_percent: i64,
    pub readiness_percent: i64,
    pub synced: i64,
    pub delayed_count: i64,
    pub delayed_until: Option<NaiveDateTime>,
    pub buffer_days: Option<i64>,
}

impl ProjectMetrics {
    pub fn from_row(row: &Value, today: NaiveDate) -> Self {
        let source = number(row, "source_chapter_count");
        let published = number(row, "rulate_chapter_count");
        let mut translated = number(row, "translated_chapter_count");
        if source > 0 {
            translated = translated.min(source);
        }
        let delayed_count = number(row, "delayed_chapter_count");
        let delayed_until = date_time(row["delayed_until"].as_str().unwrap_or(""));
        let buffer_days = delayed_until
            .filter(|_| delayed_count > 0)
            .map(|date| (date.date() - today).num_days().max(0));
        Self {
            source,
            published,
            translated,
            translated_percent: percent(translated, source),
            readiness_percent: percent(published, source),
            synced: number(row, "rulate_synced_chapter_count"),
            delayed_count,
            delayed_until,
            buffer_days,
        }
    }

    pub fn complete(self) -> bool {
        self.published > 0 && self.synced >= self.published
    }

    pub fn translated_label(self) -> String {
        if self.source == 0 {
            "—".into()
        } else {
            format!("{} / {}", self.translated, self.source)
        }
    }

    pub fn readiness_label(self) -> String {
        if self.source == 0 {
            "—".into()
        } else {
            format!("{}%", self.readiness_percent)
        }
    }

    pub fn buffer_label(self) -> String {
        self.buffer_days
            .map(|days| format!("{days} дн."))
            .unwrap_or_else(|| "—".into())
    }
}

#[cfg(test)]
mod tests {
    use super::{percent, ProjectMetrics};
    use chrono::NaiveDate;
    use serde_json::json;

    #[test]
    fn metrics_keep_unknown_source_and_translation_count_separate() {
        let today = NaiveDate::from_ymd_opt(2031, 1, 1).unwrap();
        let m = ProjectMetrics::from_row(&json!({"translated_chapter_count":7}), today);
        assert_eq!((m.translated, m.translated_percent), (7, 0));
        assert_eq!(m.translated_label(), "—");
        assert_eq!(m.readiness_label(), "—");
        assert_eq!(m.buffer_days, None);
        let m = ProjectMetrics::from_row(
            &json!({"source_chapter_count":8,
            "rulate_chapter_count":9,"translated_chapter_count":1,"rulate_synced_chapter_count":9,
            "delayed_until":"2031-01-03T00:01:00+03:00","delayed_chapter_count":1}),
            today,
        );
        assert_eq!((m.translated_percent, m.readiness_percent), (12, 100));
        assert_eq!(m.buffer_days, Some(2));
        assert!(m.complete());
        assert_eq!(percent(3, 8), 38);
    }
}
