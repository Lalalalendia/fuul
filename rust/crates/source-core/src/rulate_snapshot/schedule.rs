//! Frozen Python delayed-publication timestamp rules with caller-owned clock.
use chrono::{Datelike, NaiveDate, NaiveDateTime};
use regex::Regex;
use std::sync::OnceLock;

pub fn parse_schedule(text: &str, now: NaiveDateTime) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let raw = text
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase()
        .replace('ё', "е");
    let pattern = r"\b(\d{1,2})\s+(сентябр|феврал|декабр|октябр|ноябр|январ|апрел|август|сент|март|июня|июля|янв|фев|мар|апр|май|мая|июн|июл|авг|сен|окт|ноя|дек)[а-я]*[.,]?(?:\s+(\d{4}))?(?:\s*(?:в|,)\s*(\d{1,2})(?::(\d{2}))?\s*(?:ч|час(?:а|ов)?)?)?\b";
    let Some(m) = RE
        .get_or_init(|| Regex::new(pattern).unwrap())
        .captures(&raw)
    else {
        return String::new();
    };
    let month = match &m[2][..6.min(m[2].len())] {
        "янв" => 1,
        "фев" => 2,
        "мар" => 3,
        "апр" => 4,
        "май" | "мая" => 5,
        "июн" => 6,
        "июл" => 7,
        "авг" => 8,
        "сен" => 9,
        "окт" => 10,
        "ноя" => 11,
        "дек" => 12,
        _ => return String::new(),
    };
    let day = m[1].parse::<u32>().unwrap_or(0);
    let explicit = m
        .get(3)
        .and_then(|v| v.as_str().parse::<i32>().ok())
        .filter(|v| *v > 0);
    let hour = m
        .get(4)
        .and_then(|v| v.as_str().parse::<u32>().ok())
        .unwrap_or(0);
    let minute = m
        .get(5)
        .and_then(|v| v.as_str().parse::<u32>().ok())
        .unwrap_or(0);
    let year = explicit.unwrap_or(now.year());
    if !(1..=9999).contains(&year) {
        return String::new();
    }
    let Some(mut date) =
        NaiveDate::from_ymd_opt(year, month, day).and_then(|v| v.and_hms_opt(hour, minute, 0))
    else {
        return String::new();
    };
    if explicit.is_none() && date < now {
        let Some(next) = date.with_year(year + 1).filter(|v| v.year() <= 9999) else {
            return String::new();
        };
        date = next;
    }
    date.format("%Y-%m-%dT%H:%M").to_string()
}
