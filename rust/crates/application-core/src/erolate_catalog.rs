//! Read only the selected Erolate statistics page. No browser writes or login automation.
use crate::browser_runtime::WebDriver;
use fuul_storage_core::project_store::erolate::CatalogBook;
use reqwest::Url;
use serde_json::Value;
use std::{collections::BTreeMap, thread, time::Duration};

type Result<T> = std::result::Result<T, String>;

#[derive(Debug, PartialEq, Eq)]
pub struct Observation {
    pub books: Vec<CatalogBook>,
    pub paging: bool,
}

const DOM: &str = r#"
const anchors = document.querySelectorAll('a[href]');
const blocked = /checking your browser|just a moment|access denied|too many requests/i.test(document.title)
    || !!document.querySelector('#challenge-form,#cf-challenge-running');
if (anchors.length > 20000) return {overflow:true};
return {
    url: location.href,
    blocked,
    ready: document.readyState !== 'loading',
    paging: !!document.querySelector('a[rel="next"],.pagination,.pager,[aria-label="Pagination"]'),
    records: Array.from(anchors)
      .map(a => ({href:a.getAttribute('href') || '',title:(a.innerText || a.textContent || '').trim()}))
      .filter(a => a.href.toLowerCase().includes('/book/') || a.href.toLowerCase().startsWith('book/'))
};
"#;

pub fn stat_url(user: i64) -> Result<String> {
    if user <= 0 {
        return Err("invalid Erolate user identity".into());
    }
    Ok(format!("https://erolate.org/users/{user}/stat"))
}

fn same_origin(url: &Url) -> bool {
    url.scheme() == "https"
        && url.host_str() == Some("erolate.org")
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
}

fn book_id(base: &Url, href: &str) -> Option<i64> {
    let url = base.join(href.trim()).ok()?;
    if !same_origin(&url) {
        return None;
    }
    let mut path = url.path_segments()?;
    if !path.next()?.eq_ignore_ascii_case("book") {
        return None;
    }
    let id = path.next()?;
    if id.is_empty() || !id.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    id.parse::<i64>().ok().filter(|n| *n > 0)
}

fn title(text: &str) -> String {
    let clean = text.split_whitespace().collect::<Vec<_>>().join(" ");
    clean
        .split_once(" / ")
        .map_or(clean.as_str(), |(_, right)| right.trim())
        .to_owned()
}

fn normalize(records: &[Value]) -> Result<Vec<CatalogBook>> {
    if records.len() > 20_000 {
        return Err("Erolate catalog DOM exceeds inspection budget".into());
    }
    let base = Url::parse("https://erolate.org/").map_err(|e| e.to_string())?;
    let mut books = BTreeMap::new();
    for row in records {
        let href = row["href"].as_str().ok_or("invalid Erolate link")?;
        let Some(id) = book_id(&base, href) else {
            continue;
        };
        let name = title(row["title"].as_str().ok_or("invalid Erolate title")?);
        if name.is_empty() {
            continue;
        }
        if name.len() > 1024 || name.chars().any(char::is_control) {
            return Err("unsupported Erolate title".into());
        }
        // Identical duplicates are harmless. Conflicting titles require review.
        if books.get(&id).is_some_and(|old| old != &name) {
            return Err("conflicting duplicate Erolate catalog entry".into());
        }
        books.insert(id, name);
    }
    if books.is_empty() || books.len() > 5000 {
        return Err("empty or oversized Erolate catalog; local data unchanged".into());
    }
    Ok(books
        .into_iter()
        .map(|(book_id, title)| CatalogBook { book_id, title })
        .collect())
}

fn inspect(user: i64, value: &Value) -> Result<Observation> {
    let expected = stat_url(user)?;
    let url = value["url"].as_str().ok_or("Erolate page unavailable")?;
    let url = Url::parse(url).map_err(|_| "invalid Erolate page URL")?;
    if !same_origin(&url)
        || url.query().is_some()
        || url.fragment().is_some()
        || url.as_str().trim_end_matches('/') != expected
        || value["ready"] != true
        || value["blocked"] != false
    {
        return Err("unexpected statistics page, login or challenge; catalog not saved".into());
    }
    let paging = value["paging"]
        .as_bool()
        .ok_or("missing paging observation")?;
    let records = value["records"]
        .as_array()
        .ok_or("missing Erolate catalog")?;
    Ok(Observation {
        books: normalize(records)?,
        paging,
    })
}

pub fn read(page: &WebDriver, user: i64) -> Result<Observation> {
    page.navigate(&stat_url(user)?, 35_000)?;
    thread::sleep(Duration::from_millis(700));
    let first = inspect(user, &page.script(DOM, vec![])?)?;
    thread::sleep(Duration::from_millis(350));
    let second = inspect(user, &page.script(DOM, vec![])?)?;
    if first != second {
        return Err("Erolate catalog changed during observation; review again".into());
    }
    Ok(second)
}

#[cfg(test)]
mod tests;
