//! Original marked table, escaped fields and size-independent cover deduplication.
use super::{policy::title, random::shuffle};
use crate::{book_text::Result, rulate_snapshot::cover_url};
use regex::Regex;
use serde_json::Value;
use std::{collections::HashSet, sync::OnceLock};

pub const MARKER: &str = "FULL_CYCLE_PROJECT_ADS_V1";
const BORDERS: [&str; 8] = [
    "#d08770", "#81a1c1", "#b48ead", "#ebcb8b", "#a3be8c", "#bf616a", "#5e81ac", "#8fbcbb",
];
const COLORS: [&str; 8] = [
    "#4c566a", "#bf616a", "#a3be8c", "#5e81ac", "#2e3440", "#8fbcbb", "#b48ead", "#d08770",
];
fn escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}
fn identity(url: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"-\d+(\.[a-zA-Z0-9]+)$").unwrap())
        .replace(url, "$1")
        .to_lowercase()
}
fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
pub(super) fn cell(project: &Value, index: usize) -> String {
    let title = escape(title(project));
    let url = escape(field(project, "rulate_url"));
    let cover = escape(field(project, "cover_url"));
    let border = BORDERS[index % BORDERS.len()];
    let color = COLORS[index % COLORS.len()];
    let image = if cover.is_empty() {
        String::new()
    } else {
        format!(
            r#"<img src="{cover}" alt="Обложка книги {title}" style="height:87px; width:59px; display:block; margin-bottom:5px; border:2px solid {border};">"#
        )
    };
    format!(
        r#"<td style="padding:10px; text-align:center; vertical-align:top; border:0;"><div style="width:59px; margin:0 auto;"><a href="{url}">{image}</a><a href="{url}" style="font-size:9px; font-weight:bold; color:{color}; text-decoration:none;">{title}</a></div></td>"#
    )
}

pub fn build(projects: &[Value], seed: &str, limit: i64) -> Result<(String, Vec<Value>)> {
    if projects.len() > u32::MAX as usize {
        return Err("advertising pool too large".into());
    }
    let mut pool = Vec::new();
    let mut seen = HashSet::new();
    for row in projects {
        let book = row["rulate_book_id"].as_i64().unwrap_or(0);
        if book <= 0 || field(row, "title_ru").trim().is_empty() {
            continue;
        }
        let url = format!("https://tl.rulate.ru/book/{book}");
        if field(row, "rulate_url").trim_end_matches('/') != url {
            continue;
        }
        let cover = cover_url(field(row, "cover_url"));
        if cover.is_empty() || !seen.insert(identity(&cover)) {
            continue;
        }
        let mut prepared = row.clone();
        prepared["cover_url"] = Value::String(cover);
        pool.push(prepared);
    }
    if pool.is_empty() {
        return Ok((String::new(), pool));
    }
    shuffle(&mut pool, seed);
    pool.truncate(usize::try_from(limit.max(1)).unwrap_or(usize::MAX).min(4));
    let cells = pool
        .iter()
        .enumerate()
        .map(|(i, p)| cell(p, i))
        .collect::<Vec<_>>()
        .join("\n");
    let block = format!(
        r#"<!-- {MARKER} -->
<div style="background-color:transparent; color:#333; font-family:Arial, sans-serif; padding:20px; text-align:center;"><table style="width:100%; border-collapse:collapse; margin:0 auto; border:0; border-spacing:0;"><tbody><tr>{cells}</tr></tbody></table></div>"#
    );
    Ok((block, pool))
}
pub fn looks_like_ad(html: &str) -> bool {
    let raw = html.to_lowercase();
    if [
        "full_cycle_erolate_move_v1",
        "data-fca-erolate-migration",
        "erolate.org/book/",
    ]
    .iter()
    .any(|m| raw.contains(m))
    {
        return false;
    }
    if raw.contains(&MARKER.to_lowercase()) {
        return true;
    }
    let v = raw.replace(' ', "");
    let links = v.matches("tl.rulate.ru/book/").count().min(2);
    let covers = v.matches("tl.rulate.ru/i/book/").count().min(2);
    let styles = [
        "width:59px",
        "height:87px",
        "font-size:9px",
        "text-align:center",
    ]
    .iter()
    .filter(|s| v.contains(**s))
    .count()
    .min(2);
    usize::from(v.contains("<table")) * 2 + links + covers + styles >= 6
}
