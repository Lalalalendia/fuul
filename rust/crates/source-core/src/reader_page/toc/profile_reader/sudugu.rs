//! Public route evidence: /<book>/, /<book>/p-2.html, /<book>/<chapter>-3.html.
//! Require the last advertised catalogue entry, not merely a nonempty prefix.
use super::super::types::TocEntry;
use super::{
    route::ProfileBook,
    snapshot::{access, attr, hidden, selector},
};
use crate::html_dom::Fragment;
use std::collections::{BTreeMap, BTreeSet};

type Result<T> = std::result::Result<T, &'static str>;

fn number(s: &str) -> Option<usize> {
    let n = s.parse::<usize>().ok()?;
    (n >= 2 && n <= 200 && n.to_string() == s).then_some(n)
}

fn page_number(book: &ProfileBook, href: &str) -> Option<usize> {
    let directory = book.directory();
    let raw = href.trim();
    let path = raw
        .strip_prefix(book.origin())
        .or_else(|| raw.strip_prefix("https://sudugu.org"))
        .unwrap_or(raw);
    let file = if path.starts_with('/') {
        path.strip_prefix(directory.as_str())?
    } else {
        path
    };
    number(file.strip_prefix("p-")?.strip_suffix(".html")?)
}

fn full_heading(dom: &Fragment) -> Option<usize> {
    dom.order(dom.root()).into_iter().find(|&id| {
        let kind = &dom.nodes[id].kind;
        ["h2", "h3", "h4", "strong"]
            .iter()
            .any(|tag| selector(kind, tag))
            && dom.text(id, " ").contains("全文目录")
    })
}

fn scan_page(
    book: &ProfileBook,
    url: &str,
    html: &str,
    current: usize,
) -> Result<(Vec<TocEntry>, Option<usize>, Option<String>)> {
    let dom = access(html)?;
    let start = full_heading(&dom).ok_or("sudugu_full_catalog_heading_missing")?;
    let mut newest = None;
    let mut rows = Vec::new();
    let mut seen = BTreeSet::new();
    let mut next = None;
    for id in dom.order(dom.root()) {
        let kind = &dom.nodes[id].kind;
        if !selector(kind, "a") || hidden(kind) {
            continue;
        }
        let href = attr(kind, "href");
        let title = dom.text(id, " ");
        if id > start && ["下一页", "下一頁"].contains(&title.as_str()) {
            let n = page_number(book, href).ok_or("sudugu_unconfirmed_next_catalog")?;
            if n != current + 1 || next.is_some_and(|p| p != n) {
                return Err("sudugu_catalog_page_gap");
            }
            next = Some(n);
            continue;
        }
        let Some(target) = book.resolve(url, href) else {
            continue;
        };
        if !book.logical(&target) || title.trim().is_empty() {
            continue;
        }
        if id < start {
            if newest.is_none() {
                newest = Some(target);
            }
            continue;
        }
        if seen.insert(target.clone()) {
            rows.push(TocEntry { title, url: target });
        }
        if rows.len() > 5000 {
            return Err("sudugu_catalog_limit");
        }
    }
    if rows.is_empty() {
        return Err("sudugu_empty_catalog");
    }
    Ok((rows, next, newest))
}

pub struct SuduguCatalog {
    book: ProfileBook,
    next: Option<usize>,
    newest: String,
    rows: Vec<TocEntry>,
    seen: BTreeMap<String, String>,
}

impl SuduguCatalog {
    pub fn new(book: &ProfileBook, first: &str) -> Result<Self> {
        if book.domain() != "sudugu.org" {
            return Err("sudugu_wrong_profile");
        }
        let mut scan = Self {
            book: book.clone(),
            next: Some(1),
            newest: String::new(),
            rows: Vec::new(),
            seen: BTreeMap::new(),
        };
        scan.observe(&book.url(), first)?;
        Ok(scan)
    }

    pub fn next_url(&self) -> Option<String> {
        self.next.map(|page| {
            if page == 1 {
                self.book.url()
            } else {
                format!(
                    "{}{}p-{page}.html",
                    self.book.origin(),
                    self.book.directory()
                )
            }
        })
    }

    pub fn observe(&mut self, url: &str, html: &str) -> Result<()> {
        if self.next_url().as_deref() != Some(url) {
            return Err("sudugu_unconfirmed_catalog_page");
        }
        let current = self.next.ok_or("sudugu_catalog_complete")?;
        let (rows, next, newest) = scan_page(&self.book, url, html, current)?;
        if let Some(newest) = newest {
            if !self.newest.is_empty() && self.newest != newest {
                return Err("sudugu_catalog_changed");
            }
            self.newest = newest;
        }
        let before = self.rows.len();
        for row in rows {
            if let Some(old) = self.seen.get(&row.url) {
                if old != &row.title {
                    return Err("sudugu_catalog_conflict");
                }
                continue;
            }
            self.seen.insert(row.url.clone(), row.title.clone());
            self.rows.push(row);
        }
        if before == self.rows.len() || self.rows.len() > 5000 {
            return Err("sudugu_repeated_or_oversized_catalog");
        }
        self.next = next;
        Ok(())
    }

    pub fn finish(self) -> Result<Vec<TocEntry>> {
        if self.next.is_some()
            || self.newest.is_empty()
            || self.rows.last().map(|row| row.url.as_str()) != Some(self.newest.as_str())
        {
            return Err("sudugu_catalog_incomplete");
        }
        Ok(self.rows)
    }
}
