//! Mobile Xqishuta: consume only observed, exact book-scoped HTTPS links.
//! Opaque routes outside /read/<book>/ are not admitted by this port.
use super::types::TocEntry;
use crate::html_dom::{Fragment, Kind};
use regex::Regex;
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::OnceLock,
};

type Result<T> = std::result::Result<T, &'static str>;
const HOST: &str = "https://m.xqishuta.net";
const NAV: &[&str] = &[
    "上一页",
    "上一頁",
    "下一页",
    "下一頁",
    "上一章",
    "下一章",
    "返回目录",
    "返回目錄",
    "目录",
    "目錄",
    "加入书签",
    "加入書籤",
    "首页",
    "首頁",
    "末页",
    "末頁",
];

fn digits(s: &str) -> bool {
    !s.is_empty() && s.len() <= 20 && s.bytes().all(|b| b.is_ascii_digit())
}

fn stem(s: &str) -> bool {
    !s.is_empty() && s.len() <= 128 && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
}

fn path(href: &str) -> Option<&str> {
    let href = href.trim().split('#').next()?;
    if href.starts_with('/') && !href.starts_with("//") {
        return Some(href);
    }
    [HOST, "https://xqishuta.net", "https://www.xqishuta.net"]
        .iter()
        .find_map(|host| href.strip_prefix(*host))
        .filter(|s| s.starts_with('/'))
}

fn query_ok(query: &str) -> bool {
    !query.is_empty()
        && query.len() <= 512
        && query
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.~=&".contains(&b))
}

fn chapter_parts(value: &str) -> Option<(&str, &str, usize)> {
    let (path, query) = value
        .split_once('?')
        .map_or((value, None), |(p, q)| (p, Some(q)));
    if query.is_some_and(|q| !query_ok(q)) {
        return None;
    }
    let (book, file) = path.strip_prefix("/read/")?.split_once('/')?;
    let file = file.strip_suffix(".html")?;
    let (id, number) = match file.split_once('_') {
        Some((id, number)) => (id, number.parse::<usize>().ok()?),
        None => (file, 1),
    };
    if !digits(book) || !stem(id) || !(1..=20).contains(&number) {
        return None;
    }
    if number == 1 && file != id || number > 1 && file != format!("{id}_{number}") {
        return None;
    }
    Some((book, id, number))
}

pub fn xq_logical_chapter(book: &str, url: &str) -> bool {
    url.strip_prefix(HOST)
        .and_then(chapter_parts)
        .is_some_and(|(id, _, page)| id == book && page == 1)
}

pub(in crate::reader_page) fn first_physical(url: &str) -> bool {
    url.strip_prefix(HOST)
        .and_then(chapter_parts)
        .is_some_and(|(_, _, n)| n == 1)
}

fn page_url(book: &str, page: usize) -> String {
    if page == 1 {
        format!("{HOST}/Shtml{book}.html")
    } else {
        format!("{HOST}/Shtml{book}_{page}.html")
    }
}

fn catalog_page(book: &str, href: &str) -> Option<usize> {
    let file = path(href)?.strip_prefix("/Shtml")?.strip_suffix(".html")?;
    if file == book {
        return Some(1);
    }
    let (id, page) = file.split_once('_')?;
    if id != book {
        return None;
    }
    let n = page.parse::<usize>().ok()?;
    (n >= 2 && n.to_string() == page).then_some(n)
}

fn checked(html: &str) -> Result<Fragment> {
    let dom = Fragment::new(html);
    if dom.first(0, &["title"]).is_some_and(|id| {
        let title = dom.text(id, " ").to_lowercase();
        [
            "just a moment",
            "verify you are human",
            "checking your browser",
            "access denied",
        ]
        .iter()
        .any(|marker| title.contains(marker))
    }) {
        return Err("xq_access_refused");
    }
    Ok(dom)
}

fn in_list(dom: &Fragment, id: usize) -> bool {
    let mut parent = dom.nodes[id].parent;
    while let Some(node) = parent {
        if matches!(&dom.nodes[node].kind, Kind::Tag(_, attrs, _) if attrs
            .get("class").is_some_and(|v| v.split_whitespace().any(|c| c == "list_xm")))
        {
            return true;
        }
        parent = dom.nodes[node].parent;
    }
    false
}

fn rows(book: &str, dom: &Fragment) -> Result<Vec<TocEntry>> {
    let mut rows = Vec::new();
    for id in dom.order(dom.root()) {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[id].kind else {
            continue;
        };
        if tag != "a" || !in_list(dom, id) {
            continue;
        }
        let title = dom.text(id, " ");
        if title.is_empty() || NAV.contains(&title.as_str()) {
            continue;
        }
        let href = attrs.get("href").ok_or("xq_missing_chapter_href")?;
        let relative = path(href).ok_or("xq_unconfirmed_chapter_route")?;
        let url = format!("{HOST}{relative}");
        if !xq_logical_chapter(book, &url) {
            return Err("xq_unconfirmed_chapter_route");
        }
        rows.push(TocEntry { title, url });
        if rows.len() > 5000 {
            return Err("xq_catalog_limit");
        }
    }
    if rows.is_empty() {
        Err("xq_empty_catalog")
    } else {
        Ok(rows)
    }
}

fn pager(book: &str, current: usize, dom: &Fragment) -> Result<usize> {
    let mut advertised = BTreeSet::from([current]);
    for id in dom.order(dom.root()) {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[id].kind else {
            continue;
        };
        let href = if tag == "option" {
            attrs.get("value")
        } else if tag == "a" && ["下一页", "下一頁"].contains(&dom.text(id, " ").as_str()) {
            attrs.get("href")
        } else {
            None
        };
        let Some(href) = href else {
            continue;
        };
        let Some(page) = catalog_page(book, href) else {
            if tag == "a" {
                return Err("xq_unconfirmed_catalog_next");
            }
            continue;
        };
        if page > 200 || (tag == "a" && page != current && page != current + 1) {
            return Err("xq_catalog_page_limit_or_gap");
        }
        advertised.insert(page);
    }
    let maximum = advertised.last().copied().unwrap_or(current);
    if (current..=maximum).any(|page| !advertised.contains(&page)) {
        return Err("xq_unadvertised_catalog_gap");
    }
    Ok(maximum)
}

pub struct XqCatalog {
    book: String,
    next: usize,
    end: usize,
    rows: Vec<TocEntry>,
    seen: BTreeMap<String, String>,
}

impl XqCatalog {
    pub fn new(book: &str) -> Result<Self> {
        if !digits(book) {
            return Err("xq_invalid_book");
        }
        Ok(Self {
            book: book.into(),
            next: 1,
            end: 1,
            rows: Vec::new(),
            seen: BTreeMap::new(),
        })
    }

    pub fn next_url(&self) -> Option<String> {
        (self.next <= self.end).then(|| page_url(&self.book, self.next))
    }

    pub fn observe(&mut self, url: &str, html: &str) -> Result<()> {
        if self.next_url().as_deref() != Some(url) {
            return Err("xq_unexpected_catalog_page");
        }
        let dom = checked(html)?;
        let end = pager(&self.book, self.next, &dom)?;
        let mut pending = BTreeMap::new();
        let mut ordered = Vec::new();
        for row in rows(&self.book, &dom)? {
            if let Some(title) = self.seen.get(&row.url).or_else(|| pending.get(&row.url)) {
                if title != &row.title {
                    return Err("xq_conflicting_title");
                }
                continue;
            }
            pending.insert(row.url.clone(), row.title.clone());
            ordered.push(row);
        }
        if ordered.is_empty() || self.rows.len() + ordered.len() > 5000 {
            return Err("xq_repeated_or_oversized_catalog_page");
        }
        self.end = self.end.max(end);
        self.next += 1;
        self.seen.extend(pending);
        self.rows.extend(ordered);
        Ok(())
    }

    pub fn finish(self) -> Result<Vec<TocEntry>> {
        if self.next <= self.end || self.rows.is_empty() {
            return Err("xq_incomplete_catalog");
        }
        Ok(self.rows)
    }
}

fn counter() -> &'static Regex {
    static PAGE: OnceLock<Regex> = OnceLock::new();
    PAGE.get_or_init(|| Regex::new(r"[（(]\s*第\s*(\d+)\s*/\s*(\d+)\s*[页頁]\s*[）)]").unwrap())
}

fn next_link(dom: &Fragment, book: &str, id: &str, page: usize) -> Result<Option<String>> {
    let mut next = None;
    for node in dom.order(dom.root()) {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[node].kind else {
            continue;
        };
        if tag != "a" || !["下一页", "下一頁"].contains(&dom.text(node, " ").as_str()) {
            continue;
        }
        let href = attrs.get("href").ok_or("xq_missing_next")?;
        let value = path(href).ok_or("xq_unconfirmed_next")?;
        if chapter_parts(value) != Some((book, id, page + 1)) {
            return Err("xq_unconfirmed_next");
        }
        let target = format!("{HOST}{value}");
        if next.as_ref().is_some_and(|old| old != &target) {
            return Err("xq_ambiguous_next");
        }
        next = Some(target);
    }
    Ok(next)
}

pub(in crate::reader_page) fn continuation(url: &str, html: &str) -> Result<Option<String>> {
    let (book, id, page) = url
        .strip_prefix(HOST)
        .and_then(chapter_parts)
        .ok_or("xq_invalid_chapter")?;
    let dom = checked(html)?;
    let next = next_link(&dom, book, id, page)?;
    let text = dom.text(dom.root(), " ");
    for cap in counter().captures_iter(&text) {
        let current = cap[1]
            .parse::<usize>()
            .map_err(|_| "xq_invalid_page_counter")?;
        let total = cap[2]
            .parse::<usize>()
            .map_err(|_| "xq_invalid_page_counter")?;
        if current != page || total < page || total > 20 || next.is_some() != (page < total) {
            return Err("xq_unconfirmed_page_counter");
        }
    }
    if next.is_none() && text.contains("本章未完") {
        return Err("xq_missing_next");
    }
    Ok(next)
}

pub(in crate::reader_page) fn title_matches(title: &str, hint: &str) -> bool {
    let title = counter().replace_all(title, "");
    !title.trim().is_empty() && (hint.is_empty() || title.trim() == hint.trim())
}

fn noise(line: &str) -> bool {
    if NAV.contains(&line) || counter().find(line).is_some_and(|m| m.as_str() == line) {
        return true;
    }
    if line.starts_with('（') || line.starts_with('(') {
        if line.contains("本章未完") || line.contains("本章") && line.contains("阅读") {
            return true;
        }
    }
    line.starts_with("最新")
        && line.chars().count() <= 160
        && [
            "网址", "網址", "域名", "小说", "小說", "章节", "章節", "阅读", "閱讀",
        ]
        .iter()
        .any(|marker| line.contains(marker))
}

pub(in crate::reader_page) fn clean_body(raw: &str, title: &str, page_title: &str) -> String {
    raw.lines()
        .map(str::trim)
        .filter(|line| !line.is_empty() && *line != title && *line != page_title && !noise(line))
        .collect::<Vec<_>>()
        .join("\n")
}

#[cfg(test)]
#[path = "xq/tests.rs"]
mod tests;
