//! Pure Rulate snapshot normalization: reject malformed/incomplete evidence rather than drop rows.
mod schedule;
mod structure;

pub use schedule::parse_schedule;
pub use structure::inspect;

use crate::book_text::Result;
use chrono::NaiveDateTime;
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::HashSet, sync::OnceLock};

fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}

fn collapsed(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

pub fn lifecycle(s: &str) -> Option<&'static str> {
    let lower = collapsed(s).to_lowercase().replace('ё', "е");
    for (state, markers) in [
        (
            "active",
            &["в работе", "в процессе", "активен", "активна", "активный"][..],
        ),
        (
            "completed",
            &[
                "завершен",
                "завершена",
                "завершено",
                "закончен",
                "закончена",
            ][..],
        ),
        (
            "archive",
            &["брошен", "брошена", "заброшен", "заброшена"][..],
        ),
    ] {
        if markers.iter().any(|m| lower.contains(m)) {
            return Some(state);
        }
    }
    None
}

pub fn chapter_number(s: &str) -> Result<Option<i64>> {
    static RE: OnceLock<Regex> = OnceLock::new();
    let m = RE
        .get_or_init(|| Regex::new(r"(?i)^\s*глава\s+(\d+)\b").unwrap())
        .captures(s);
    m.map(|m| m[1].parse::<i64>().map_err(|e| e.into()))
        .transpose()
}

fn chapter_url(href: &str, book: i64, id: i64) -> Result<String> {
    let expected = format!("https://tl.rulate.ru/book/{book}/{id}");
    let href = href.trim();
    let url = if href.starts_with('/') && !href.starts_with("//") {
        format!("https://tl.rulate.ru{href}")
    } else {
        href.to_owned()
    };
    let raw = url.trim_end_matches('/');
    let normalized = ["/ready_new", "/ready", "/read"]
        .iter()
        .find_map(|s| raw.strip_suffix(s))
        .unwrap_or(raw);
    if normalized != expected {
        return Err("chapter URL is outside exact snapshot book/ID".into());
    }
    Ok(expected)
}

fn row(item: &Value, book: i64, order: usize, now: NaiveDateTime) -> Result<Value> {
    static ID: OnceLock<Regex> = OnceLock::new();
    let raw = field(item, "dataId");
    let raw = if raw.is_empty() {
        field(item, "rowId")
    } else {
        raw
    };
    let id = ID
        .get_or_init(|| Regex::new(r"\d+").unwrap())
        .find(raw)
        .ok_or("missing chapter ID")?
        .as_str()
        .parse::<i64>()?;
    let title = field(item, "title").trim();
    if id <= 0 || title.is_empty() {
        return Err("invalid snapshot chapter identity".into());
    }
    let delayed = item["isDelayed"].as_bool().ok_or("missing delayed flag")?;
    let paid = item["isPaid"].as_bool().ok_or("missing paid flag")?;
    let text = if delayed {
        field(item, "scheduleText").trim()
    } else {
        ""
    };
    let status = field(item, "chapterStatus");
    Ok(
        json!({"toc_order":order,"rulate_chapter_id":id,"chapter_number":chapter_number(title)?,
        "chapter_title":title,"chapter_url":chapter_url(field(item,"href"),book,id)?,
        "is_paid":paid,"is_delayed":delayed,"scheduled_at":parse_schedule(text,now),
        "scheduled_text":text,"chapter_status":if status.is_empty() {"3"} else {status}}),
    )
}

pub fn cover_url(raw: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let raw = raw.trim();
    let raw = if raw.starts_with("//") {
        format!("https:{raw}")
    } else if raw.starts_with('/') {
        format!("https://tl.rulate.ru{raw}")
    } else {
        raw.to_owned()
    };
    if !raw.starts_with("https://tl.rulate.ru/i/book/") {
        return String::new();
    }
    let Some(m) = RE
        .get_or_init(|| {
            Regex::new(r"(?i)^(.*?/i/book/\d+/\d+/\d+)(-\d+)?(\.[a-z0-9]+)(?:\?.*)?$").unwrap()
        })
        .captures(&raw)
    else {
        return String::new();
    };
    format!(
        "{}{}{}",
        &m[1],
        m.get(2).map_or("-220220", |s| s.as_str()),
        &m[3]
    )
}

pub fn normalize(snapshot: &Value, book: i64, now: NaiveDateTime) -> Result<Value> {
    if book <= 0 || snapshot["bookDetected"] != true {
        return Err("book page not recognized".into());
    }
    let items = snapshot["items"]
        .as_array()
        .ok_or("missing snapshot items")?;
    if snapshot["rowCount"].as_u64() != Some(items.len() as u64) || snapshot["tocComplete"] != true
    {
        return Err("unconfirmed or incomplete TOC".into());
    }
    let mut ids = HashSet::new();
    let mut chapters = Vec::new();
    for (index, item) in items.iter().enumerate() {
        let row = row(item, book, index + 1, now)?;
        if !ids.insert(row["rulate_chapter_id"].as_i64().unwrap_or(0)) {
            return Err("duplicate remote chapter ID".into());
        }
        chapters.push(row);
    }
    let status = collapsed(field(snapshot, "siteStatus"));
    Ok(
        json!({"chapters":chapters,"cover_url":cover_url(field(snapshot,"coverUrl")),
        "site_status":status,"lifecycle_status":lifecycle(&status),
        "bookmark_count":snapshot["bookmarkCount"],"genres":snapshot["genres"],"tags":snapshot["tags"]}),
    )
}
