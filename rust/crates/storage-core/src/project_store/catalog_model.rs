//! Catalog keys, row access and validated URL identities.
use super::base::clean;
use regex::Regex;
use serde_json::Value;
use std::{collections::BTreeMap, sync::OnceLock};

pub(super) type Key = (String, i64);
pub(super) type Books = BTreeMap<Key, Value>;
pub(super) type Projects = BTreeMap<i64, Value>;
pub(super) fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
pub(super) fn num(v: &Value, k: &str) -> i64 {
    v[k].as_i64().unwrap_or(0)
}
pub(super) fn first<'a>(values: &[&'a str]) -> &'a str {
    values.iter().copied().find(|v| !v.is_empty()).unwrap_or("")
}
fn set(v: &mut Value, k: &str, x: Value) {
    v[k] = x;
}
fn url_parts(raw: &str) -> Option<(String, String, String)> {
    static URL: OnceLock<Regex> = OnceLock::new();
    let raw = clean(raw);
    let c = URL
        .get_or_init(|| {
            Regex::new(r"(?i)^https?://([^/?#]+)([^?#]*)(?:\?([^#]*))?(?:#.*)?$").unwrap()
        })
        .captures(raw)?;
    let authority = c.get(1)?.as_str().rsplit('@').next()?;
    let host = if authority.starts_with('[') {
        authority.split_once(']')?.0.trim_start_matches('[')
    } else {
        authority.split(':').next()?
    };
    if host.is_empty() || host.chars().any(|c| c.is_whitespace()) {
        return None;
    }
    Some((
        host.to_lowercase(),
        c.get(2).map(|m| m.as_str()).unwrap_or("").to_owned(),
        c.get(3).map(|m| m.as_str()).unwrap_or("").to_owned(),
    ))
}
pub fn rulate_id(url: &str) -> i64 {
    let Some((host, path, _)) = url_parts(url) else {
        return 0;
    };
    if !matches!(
        host.trim_end_matches('.'),
        "rulate.ru" | "www.rulate.ru" | "tl.rulate.ru" | "www.tl.rulate.ru"
    ) {
        return 0;
    }
    let Some(n) = path.strip_prefix("/book/") else {
        return 0;
    };
    let n = n.strip_suffix('/').unwrap_or(n);
    if n.is_empty() || !n.bytes().all(|b| b.is_ascii_digit()) {
        return 0;
    }
    n.parse::<i64>().ok().filter(|v| *v > 0).unwrap_or(0)
}
pub(super) fn source_identity(url: &str) -> String {
    let Some((host, path, query)) = url_parts(url) else {
        return String::new();
    };
    format!(
        "{}{}?{}",
        host.strip_prefix("www.").unwrap_or(&host),
        first(&[path.trim_end_matches('/'), "/"]),
        query
    )
}
