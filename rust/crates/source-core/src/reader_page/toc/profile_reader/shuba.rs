//! Shubaowb exposes numbered directory pages and numbered logical chapters.
//! Require the complete advertised directory and a continuous chapter sequence.
use super::super::types::TocEntry;
use super::{
    route::ProfileBook,
    snapshot::{access, attr, hidden, selector},
};
use crate::html_dom::Fragment;
use std::collections::{BTreeMap, BTreeSet};

type Result<T> = std::result::Result<T, &'static str>;

fn number(raw: &str, max: usize) -> Option<usize> {
    let value = raw.parse::<usize>().ok()?;
    (value > 0 && value <= max && raw == value.to_string()).then_some(value)
}

fn dir_number(book: &ProfileBook, raw: &str) -> Option<usize> {
    if let Some(n) = number(raw, 200) {
        return Some(n);
    }
    let prefix = format!("{}dir/", book.directory());
    let path = raw
        .strip_prefix(book.origin())
        .or_else(|| raw.strip_prefix("https://www.shubaowb.com"))
        .unwrap_or(raw);
    let value = if path.starts_with('/') {
        path.strip_prefix(prefix.as_str())?
    } else {
        path
    };
    number(value.strip_suffix(".html")?, 200)
}

fn advertised(book: &ProfileBook, dom: &Fragment) -> Result<usize> {
    let mut found = None;
    for id in dom.order(dom.root()) {
        if !selector(&dom.nodes[id].kind, "select") || hidden(&dom.nodes[id].kind) {
            continue;
        }
        let mut pages = BTreeSet::new();
        let mut options = 0usize;
        for node in dom.order(id) {
            let kind = &dom.nodes[node].kind;
            if selector(kind, "option") {
                options += 1;
                if let Some(page) = dir_number(book, attr(kind, "value")) {
                    pages.insert(page);
                }
            }
        }
        if pages.is_empty() {
            continue;
        }
        if options != pages.len() || pages.iter().copied().ne(1..=pages.len()) {
            return Err("shuba_catalog_pager_gap");
        }
        if found.is_some_and(|n| n != pages.len()) {
            return Err("shuba_catalog_pager_conflict");
        }
        found = Some(pages.len());
    }
    found.ok_or("shuba_catalog_pager_unconfirmed")
}

fn rows(book: &ProfileBook, url: &str, dom: &Fragment) -> Result<BTreeMap<usize, TocEntry>> {
    let mut rows = BTreeMap::new();
    for id in dom.order(dom.root()) {
        let kind = &dom.nodes[id].kind;
        if !selector(kind, "a") || hidden(kind) {
            continue;
        }
        let Some(target) = book.resolve(url, attr(kind, "href")) else {
            continue;
        };
        if !book.logical(&target) {
            continue;
        }
        let Some(n) = target
            .rsplit('/')
            .next()
            .and_then(|s| s.strip_suffix(".html"))
            .and_then(|s| number(s, 5000))
        else {
            continue;
        };
        let title = dom.text(id, " ");
        if title.trim().is_empty()
            || ["开始阅读", "開始閱讀", "阅读", "閱讀"].contains(&title.as_str())
        {
            continue;
        }
        let row = TocEntry {
            title,
            url: target,
        };
        if let Some(old) = rows.insert(n, row.clone()) {
            if old != row {
                return Err("shuba_catalog_conflicting_title");
            }
        }
    }
    if rows.is_empty() {
        return Err("shuba_catalog_empty_page");
    }
    Ok(rows)
}

pub struct ShubaCatalog {
    book: ProfileBook,
    pages: usize,
    next: usize,
    rows: BTreeMap<usize, TocEntry>,
}

impl ShubaCatalog {
    pub fn new(book: &ProfileBook, first: &str) -> Result<Self> {
        if book.domain() != "shubaowb.com" {
            return Err("shuba_wrong_profile");
        }
        let mut scan = Self {
            book: book.clone(),
            pages: advertised(book, &access(first)?)?,
            next: 1,
            rows: BTreeMap::new(),
        };
        scan.observe(&book.url(), first)?;
        Ok(scan)
    }

    pub fn next_url(&self) -> Option<String> {
        (self.next <= self.pages).then(|| {
            format!(
                "{}{}dir/{}.html",
                self.book.origin(),
                self.book.directory(),
                self.next
            )
        })
    }

    pub fn observe(&mut self, url: &str, html: &str) -> Result<()> {
        if self.next_url().as_deref() != Some(url) {
            return Err("shuba_unconfirmed_catalog_page");
        }
        let dom = access(html)?;
        if advertised(&self.book, &dom)? != self.pages {
            return Err("shuba_catalog_pager_changed");
        }
        let pending = rows(&self.book, url, &dom)?;
        let mut added = 0;
        for (index, row) in pending {
            if let Some(old) = self.rows.get(&index) {
                if old != &row {
                    return Err("shuba_catalog_conflicting_title");
                }
            } else {
                if index != self.rows.len() + 1 {
                    return Err("shuba_catalog_chapter_gap");
                }
                self.rows.insert(index, row);
                added += 1;
            }
        }
        if added == 0 {
            return Err("shuba_catalog_repeated_page");
        }
        self.next += 1;
        Ok(())
    }

    pub fn finish(self) -> Result<Vec<TocEntry>> {
        if self.next <= self.pages || self.rows.is_empty() {
            return Err("shuba_catalog_incomplete");
        }
        Ok(self.rows.into_values().collect())
    }
}
