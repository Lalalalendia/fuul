//! Erolate migration notice, distinct from ordinary Rulate advertisements.
use super::{random::shuffle, render::cell};
use crate::{book_text::Result, rulate_snapshot::cover_url};
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub const EROLATE_MARKER: &str = "FULL_CYCLE_EROLATE_MOVE_V1";
const REFERRAL: i64 = 326;

fn book_id(row: &Value) -> Result<i64> {
    row["book_id"]
        .as_i64()
        .filter(|id| *id > 0)
        .ok_or_else(|| "invalid Erolate book identity".into())
}

/// Only a caller's reviewed matched pool can enter the notice. Preserve the
/// Python shuffle and exact HTML format so historical receipt hashes compare.
pub fn build_notice(current: i64, pool: &[Value], seed: &str) -> Result<(String, Vec<i64>)> {
    if current <= 0 || pool.len() > 5000 {
        return Err("invalid or oversized Erolate advertising pool".into());
    }
    let mut by_id = BTreeMap::new();
    for row in pool {
        let id = book_id(row)?;
        let title = row["title"].as_str().unwrap_or("").trim();
        if title.is_empty() || title.len() > 1024 || title.chars().any(char::is_control) {
            return Err("invalid Erolate advertisement title".into());
        }
        let card = json!({
            "title_ru": title,
            "rulate_url": format!("https://erolate.org/book/{id}/?ref={REFERRAL}"),
            "cover_url": cover_url(row["cover_url"].as_str().unwrap_or(""))
        });
        if by_id.insert(id, card).is_some() {
            return Err("duplicate Erolate advertising book".into());
        }
    }
    let own = by_id
        .remove(&current)
        .ok_or("current Erolate book absent from matched pool")?;
    let mut others: Vec<_> = by_id.into_iter().collect();
    let fallback = current.to_string();
    shuffle(&mut others, if seed.is_empty() { &fallback } else { seed });
    let chosen: Vec<_> = std::iter::once((current, own))
        .chain(others.into_iter().take(3))
        .collect();
    let cells = chosen
        .iter()
        .enumerate()
        .map(|(index, (_, row))| cell(row, index))
        .collect::<Vec<_>>()
        .join("");
    let html = format!(
        "<!-- {EROLATE_MARKER} --><div data-fca-erolate-migration=\"{EROLATE_MARKER}\" \
         style=\"background-color:transparent; color:#333; font-family:Arial,sans-serif; \
         padding:20px; text-align:center;\"><p><strong>Переводы переехали на Erolate</strong></p>\
         <table style=\"width:100%; border-collapse:collapse; margin:0 auto; border:0; \
         border-spacing:0;\"><tbody><tr>{cells}</tr></tbody></table></div>"
    );
    Ok((html, chosen.into_iter().map(|(id, _)| id).collect()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use super::super::render::looks_like_ad;

    #[test]
    fn current_first_deterministic_and_separate_from_rulate_ads() {
        let rows: Vec<_> = (1..=7)
            .map(|id| json!({"book_id":id,"title":format!("Книга {id}"),"cover_url":""}))
            .collect();
        let (html, ids) = build_notice(4, &rows, "chapter").unwrap();
        assert_eq!(ids[0], 4);
        assert_eq!(ids.len(), 4);
        assert_eq!(
            build_notice(4, &rows, "chapter").unwrap(),
            (html.clone(), ids.clone())
        );
        assert!(!looks_like_ad(&html));
        assert!(!html.contains("<img"));
        for id in ids {
            assert!(html.contains(&format!("https://erolate.org/book/{id}/?ref=326")));
        }
    }

    #[test]
    fn escapes_title_and_refuses_duplicate_or_missing_book() {
        let row = json!({"book_id":1,"title":"<script> & ' \"","cover_url":"https://evil.test/image.jpg"});
        let (html, _) = build_notice(1, std::slice::from_ref(&row), "").unwrap();
        assert!(html.contains("&lt;script&gt; &amp; &#x27; &quot;"));
        assert!(!html.contains("evil.test"));
        assert!(build_notice(2, std::slice::from_ref(&row), "").is_err());
        assert!(build_notice(1, &[row.clone(), row], "").is_err());
    }
}
