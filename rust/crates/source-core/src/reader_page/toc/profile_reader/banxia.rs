//! Only normal, complete visible browser snapshots. Do not decode or reorder
//! obfuscated text, read hidden content, or infer opaque physical-page IDs.
use super::{
    super::types::{ReaderPage, TocEntry},
    route::ProfileBook,
};
use serde_json::Value;
use std::collections::BTreeMap;

type Result<T> = std::result::Result<T, &'static str>;

fn complete(snapshot: &Value) -> bool {
    snapshot["blocked"] == false
        && snapshot["restricted"] == false
        && snapshot["ready"] == true
        && snapshot["complete"] == true
}

fn normalized(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

pub fn banxia_catalog(book: &ProfileBook, snapshot: &Value) -> Result<Vec<TocEntry>> {
    if !book.browser_only() || !complete(snapshot) {
        return Err("banxia_catalog_not_confirmed");
    }
    let count = snapshot["count"]
        .as_u64()
        .filter(|&n| n > 0 && n <= 5000)
        .ok_or("banxia_missing_count")? as usize;
    let input = snapshot["rows"].as_array().ok_or("banxia_missing_rows")?;
    let mut rows = Vec::new();
    let mut seen = BTreeMap::new();
    for row in input {
        let href = row["url"].as_str().ok_or("banxia_missing_url")?;
        let url = book
            .resolve(&book.url(), href)
            .ok_or("banxia_unconfirmed_url")?;
        let title = normalized(row["title"].as_str().ok_or("banxia_missing_title")?);
        if !book.logical(&url) || title.is_empty() || title.len() > 1024 {
            return Err("banxia_invalid_row");
        }
        if let Some(old) = seen.get(&url) {
            if old != &title {
                return Err("banxia_conflicting_row");
            }
            continue;
        }
        seen.insert(url.clone(), title.clone());
        rows.push(TocEntry { title, url });
        if rows.len() > count {
            return Err("banxia_catalog_count_changed");
        }
    }
    if rows.len() != count {
        return Err("banxia_incomplete_catalog");
    }
    Ok(rows)
}

fn partial(text: &str) -> bool {
    [
        "本章未完",
        "本章未結束",
        "本章未结束",
        "下一頁繼續閱讀",
        "下一页继续阅读",
    ]
    .iter()
    .any(|marker| text.contains(marker))
}

fn suspicious_order(text: &str) -> bool {
    text.lines()
        .any(|line| line.trim_start().starts_with(['。', '？', '！', '，']))
}

pub fn banxia_chapter(snapshot: &Value, expected: &str) -> Result<ReaderPage> {
    if !complete(snapshot) || snapshot["normal_order"] != true {
        return Err("banxia_visible_text_not_confirmed");
    }
    let title = normalized(snapshot["title"].as_str().ok_or("banxia_missing_title")?);
    if title.is_empty() || title != normalized(expected) {
        return Err("banxia_title_mismatch_or_multipart");
    }
    let text = snapshot["text"]
        .as_str()
        .ok_or("banxia_missing_text")?
        .trim();
    if partial(text) || suspicious_order(text) || text.len() > 2 * 1024 * 1024 {
        return Err("banxia_incomplete_or_unconfirmed_text_order");
    }
    let count = text.chars().count();
    if count < 40 {
        return Err("banxia_empty_text");
    }
    let warning = if count < 200 {
        format!("short chapter accepted: {count} < 200")
    } else {
        String::new()
    };
    Ok(ReaderPage {
        title,
        text: text.to_owned(),
        warning,
    })
}
