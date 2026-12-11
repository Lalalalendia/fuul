//! Original ProjectTableModel display projection, kept in Rust.
use chrono::{DateTime, NaiveDate, NaiveDateTime};
use serde_json::{json, Value};

fn count(row: &Value, key: &str) -> i64 {
    row[key].as_i64().unwrap_or(0).max(0)
}

fn text<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("").trim()
}

fn translating(row: &Value) -> bool {
    text(row, "stage").eq_ignore_ascii_case("translator")
        && matches!(
            text(row, "status").to_ascii_lowercase().as_str(),
            "translation_preparing"
                | "glossary_preparing"
                | "glossary_running"
                | "translation_running"
        )
}

fn title(row: &Value) -> String {
    let mut value = String::new();
    if row["is_pinned"].as_i64().unwrap_or(0) != 0 {
        value.push_str("📌 ");
    }
    if translating(row) {
        value.push_str("▶ ");
    }
    value.push_str(row["title_ru"].as_str().unwrap_or(""));
    value
}

fn day(value: &str) -> Option<NaiveDate> {
    NaiveDate::parse_from_str(value, "%Y-%m-%d")
        .ok()
        .or_else(|| {
            DateTime::parse_from_rfc3339(value)
                .ok()
                .map(|date| date.date_naive())
        })
        .or_else(|| {
            [
                "%Y-%m-%dT%H:%M:%S%.f",
                "%Y-%m-%d %H:%M:%S%.f",
                "%Y-%m-%dT%H:%M",
                "%Y-%m-%d %H:%M",
            ]
            .into_iter()
            .find_map(|format| NaiveDateTime::parse_from_str(value, format).ok())
            .map(|date| date.date())
        })
}

fn buffer(row: &Value, today: NaiveDate) -> String {
    if count(row, "delayed_chapter_count") == 0 {
        return "—".into();
    }
    day(text(row, "delayed_until"))
        .map(|date| format!("{} дн.", (date - today).num_days().max(0)))
        .unwrap_or_else(|| "—".into())
}

fn readiness(published: i64, total: i64) -> String {
    if total == 0 {
        return "—".into();
    }
    // Python round ties to even. Widen before multiplying.
    let numerator = i128::from(published.min(total)) * 100;
    let denominator = i128::from(total);
    let (whole, rem) = (numerator / denominator, numerator % denominator);
    let increment = rem * 2 > denominator || (rem * 2 == denominator && whole % 2 == 1);
    format!("{}%", whole + i128::from(increment))
}

fn colors(row: &Value, cover: bool, chapters: i64) -> Vec<&'static str> {
    let lifecycle = match text(row, "lifecycle_status").to_ascii_lowercase().as_str() {
        "" | "active" => "#e9f7ea",
        "completed" => "#e8f1fb",
        "archive" => "#eeeeee",
        _ => "",
    };
    let base = if translating(row) {
        "#fff4cc"
    } else {
        lifecycle
    };
    let mut colors = vec![base; 10];
    if !cover && !translating(row) {
        colors[2] = "#fff3cd";
    }
    if chapters > 0 && count(row, "rulate_synced_chapter_count") >= chapters {
        colors[3] = "#d9f2d9";
    }
    colors
}

pub(super) fn project(row: &Value, today: NaiveDate) -> Value {
    let id = row["id"].as_i64().unwrap_or(0);
    let book = count(row, "rulate_book_id");
    let chapters = count(row, "rulate_chapter_count");
    let total = count(row, "source_chapter_count");
    let translated = count(row, "translated_chapter_count").min(total);
    let cover = !text(row, "cover_url").is_empty();
    let source = text(row, "source_domain_display");
    json!({
        "id": id, "eligible": book > 0 && count(row, "account_id") > 0,
        "colors": colors(row, cover, chapters), "missing_cover": !cover,
        "cells": [
            json!(id), json!(title(row)), json!(if cover {"✅"} else {"⚠ Нет"}),
            json!(chapters), json!(book), json!(if source.is_empty() {"—"} else {source}),
            json!(if total == 0 {"—".into()} else {format!("{translated} / {total}")}),
            json!(buffer(row, today)), json!(readiness(chapters,total)),
            if row["rulate_bookmark_count"].is_null() {json!("—")} else {row["rulate_bookmark_count"].clone()}
        ]
    })
}

#[cfg(test)]
mod tests {
    use super::{project, readiness};
    use chrono::NaiveDate;
    use serde_json::json;

    #[test]
    fn original_columns_rounding_and_unknown_bookmarks() {
        let today = NaiveDate::from_ymd_opt(2031, 1, 1).unwrap();
        let row = json!({"id":3,"account_id":1,"rulate_book_id":8,"title_ru":"Книга",
            "is_pinned":1,"stage":"translator","status":"translation_running",
            "rulate_chapter_count":1,"source_chapter_count":8,"translated_chapter_count":3,
            "rulate_synced_chapter_count":1,"delayed_chapter_count":2,"delayed_until":"2031-01-03T10:00"});
        let value = project(&row, today);
        assert_eq!(
            value["cells"],
            json!([
                3,
                "📌 ▶ Книга",
                "⚠ Нет",
                1,
                8,
                "—",
                "3 / 8",
                "2 дн.",
                "12%",
                "—"
            ])
        );
        assert_eq!(value["colors"][3], "#d9f2d9");
        assert_eq!(value["colors"][0], "#fff4cc");
        assert_eq!(readiness(3, 8), "38%");
        assert_eq!(readiness(9, 8), "100%");
        assert_eq!(readiness(0, 0), "—");
    }
}
