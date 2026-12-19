//! Original stable column ordering followed by pinned and translating groups.
use crate::desktop::{
    casefold::fold,
    metrics::{id, translating, ProjectMetrics},
};
use chrono::NaiveDate;
use serde_json::Value;
use std::cmp::Reverse;

#[derive(Clone, Copy)]
pub(super) struct SortSpec {
    column: i32,
    descending: bool,
    today: NaiveDate,
}

impl Default for SortSpec {
    fn default() -> Self {
        Self {
            column: 4,
            descending: true,
            today: NaiveDate::MIN,
        }
    }
}

#[derive(Eq, Ord, PartialEq, PartialOrd)]
enum Key {
    Number(i64),
    Text(String),
    Pair(i64, i64),
    Optional(Option<i64>),
}

fn text<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn groups(row: &Value) -> (bool, bool) {
    (
        row["is_pinned"].as_i64().unwrap_or(0) == 0,
        !translating(row),
    )
}

impl SortSpec {
    pub(super) fn new(column: i32, descending: bool, today: NaiveDate) -> Result<Self, String> {
        if !(-1..=9).contains(&column) {
            return Err("unknown project sort column".into());
        }
        Ok(Self {
            column,
            descending,
            today,
        })
    }

    fn column_key(self, row: &Value) -> Key {
        match self.column {
            1 => Key::Text(fold(text(row, "title_ru"))),
            2 => Key::Number(i64::from(!text(row, "cover_url").trim().is_empty())),
            3 => Key::Number(row["rulate_chapter_count"].as_i64().unwrap_or(0)),
            4 => Key::Number(row["rulate_book_id"].as_i64().unwrap_or(0)),
            5 => Key::Text(fold(text(row, "source_domain_display"))),
            6 => {
                let m = ProjectMetrics::from_row(row, self.today);
                Key::Pair(m.translated_percent, m.translated)
            }
            7 => Key::Number(
                ProjectMetrics::from_row(row, self.today)
                    .buffer_days
                    .unwrap_or(0),
            ),
            8 => Key::Number(ProjectMetrics::from_row(row, self.today).readiness_percent),
            9 => Key::Optional(row["rulate_bookmark_count"].as_i64()),
            _ => Key::Number(id(row)),
        }
    }

    fn working_key(self, row: &Value) -> ((bool, bool), i64, i64, String, i64) {
        let lifecycle = match text(row, "lifecycle_status")
            .trim()
            .to_ascii_lowercase()
            .as_str()
        {
            "" | "active" => 0,
            "completed" => 1,
            "archive" => 2,
            _ => 3,
        };
        let buffer = if lifecycle == 0 {
            ProjectMetrics::from_row(row, self.today)
                .buffer_days
                .unwrap_or(0)
        } else {
            1_000_000_000
        };
        (
            groups(row),
            lifecycle,
            buffer,
            fold(text(row, "title_ru").trim()),
            id(row),
        )
    }

    pub(super) fn apply(self, rows: &mut [Value]) {
        if self.column == -1 {
            rows.sort_by_cached_key(|row| self.working_key(row));
        } else if self.descending {
            rows.sort_by_cached_key(|row| (groups(row), Reverse(self.column_key(row))));
        } else {
            rows.sort_by_cached_key(|row| (groups(row), self.column_key(row)));
        }
    }
}

#[cfg(test)]
mod tests;
