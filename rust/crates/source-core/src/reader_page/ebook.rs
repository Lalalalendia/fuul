//! FFXS8 stores physical ebook slices, not logical chapters.
//! Retain only marker locations during catalogue scanning.
use super::toc::TocEntry;
use crate::html_dom::{Fragment, Kind};
use regex::Regex;
use std::{collections::BTreeSet, sync::OnceLock};

type Result<T> = std::result::Result<T, &'static str>;

const HOST: &str = "https://www.ffxs8.com";
const MAX: usize = 5000;
const MAX_SPAN: usize = 64;

fn book_valid(book: &str) -> bool {
    !book.is_empty() && book.len() <= 20 && book.bytes().all(|c| c.is_ascii_digit())
}

fn number(value: &str) -> Option<usize> {
    let n = value.parse::<usize>().ok()?;
    (n > 0 && n <= MAX && n.to_string() == value).then_some(n)
}

fn physical_url(book: &str, section: usize) -> String {
    format!("{HOST}/trxs/{book}/{section}.html")
}

fn section_number(book: &str, href: &str) -> Option<usize> {
    let href = href.split(['?', '#']).next()?.trim().trim_end_matches('/');
    let path = href
        .strip_prefix(HOST)
        .or_else(|| href.strip_prefix("https://ffxs8.com"))
        .unwrap_or(href);
    let prefix = format!("/trxs/{book}/");
    let id = path.strip_prefix(prefix.as_str())?.strip_suffix(".html")?;
    let n = id.parse::<usize>().ok()?;
    (n > 0 && n.to_string() == id).then_some(n)
}

fn heading(line: &str) -> Option<(usize, String)> {
    static HEADING: OnceLock<Regex> = OnceLock::new();
    let line = line
        .chars()
        .map(|c| match c {
            '０'..='９' => char::from_u32(u32::from(c) - 0xff10 + 0x30).unwrap_or(c),
            _ => c,
        })
        .collect::<String>();
    let re = HEADING.get_or_init(|| {
        Regex::new(r"^\s*(?:第\s*)?0*([0-9]{1,6})\s*章\s*[：:、.．\-—]?\s*(.*?)\s*$").unwrap()
    });
    let cap = re.captures(&line)?;
    let n = cap.get(1)?.as_str().parse::<usize>().ok()?;
    if n == 0 {
        return None;
    }
    let tail = cap
        .get(2)?
        .as_str()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    let title = if tail.is_empty() {
        format!("第{n}章")
    } else {
        format!("第{n}章 {tail}")
    };
    Some((n, title))
}

fn checked_dom(html: &str) -> Result<Fragment> {
    let dom = Fragment::new(html);
    if dom.first(0, &["title"]).is_some_and(|id| {
        let title = dom.text(id, " ").to_lowercase();
        [
            "just a moment",
            "checking your browser",
            "verify you are human",
            "access denied",
        ]
        .iter()
        .any(|marker| title.contains(marker))
    }) {
        return Err("ebook_access_refused");
    }
    Ok(dom)
}

fn class(kind: &Kind, value: &str) -> bool {
    matches!(kind, Kind::Tag(_, attrs, _) if attrs.get("class")
        .is_some_and(|s| s.split_whitespace().any(|c| c == value)))
}

fn remove_noise(dom: &mut Fragment) {
    for node in &mut dom.nodes {
        if let Kind::Tag(tag, _, _) = &node.kind {
            if matches!(
                tag.as_str(),
                "script" | "style" | "noscript" | "ins" | "nav"
            ) || [
                "mPage", "next_pre", "hotlist", "ads", "ad", "advert", "banner",
            ]
            .iter()
            .any(|marker| class(&node.kind, marker))
            {
                node.removed = true;
            }
        }
    }
}

fn lines(html: &str) -> Result<Vec<String>> {
    let mut dom = checked_dom(html)?;
    remove_noise(&mut dom);
    let mut candidates = dom
        .order(dom.root())
        .into_iter()
        .filter(|&id| class(&dom.nodes[id].kind, "content"));
    let root = candidates.next().ok_or("ebook_missing_body")?;
    if candidates.next().is_some() {
        return Err("ebook_ambiguous_body");
    }
    let text = dom.text(root, "\n");
    let rows = text
        .lines()
        .map(|line| line.replace('\u{3000}', " ").trim().to_owned())
        .filter(|line| !line.is_empty())
        .collect::<Vec<_>>();
    if rows.is_empty() {
        return Err("ebook_empty_slice");
    }
    Ok(rows)
}

fn declared_count(dom: &Fragment) -> Result<Option<usize>> {
    static COUNT: OnceLock<Regex> = OnceLock::new();
    let re =
        COUNT.get_or_init(|| Regex::new(r"[（(]\s*1\s*[-~—–至到]\s*([0-9]{1,6})\s*[）)]").unwrap());
    let mut found = None;
    for tag in ["h1", "title"] {
        let Some(id) = dom.first(0, &[tag]) else {
            continue;
        };
        let text = dom.text(id, " ");
        if let Some(cap) = re.captures(&text) {
            let count = number(&cap[1]).ok_or("ebook_count_limit")?;
            if found.is_some_and(|previous| previous != count) {
                return Err("ebook_conflicting_count");
            }
            found = Some(count);
        }
    }
    Ok(found)
}

fn sections(book: &str, dom: &Fragment) -> Result<usize> {
    let mut seen = BTreeSet::new();
    for id in dom.order(dom.root()) {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[id].kind else {
            continue;
        };
        if tag != "a" {
            continue;
        }
        let Some(href) = attrs.get("href") else {
            continue;
        };
        if let Some(n) = section_number(book, href) {
            if n > MAX {
                return Err("ebook_physical_catalog_limit");
            }
            seen.insert(n);
        }
    }
    if seen.is_empty() || seen.iter().copied().ne(1..=seen.len()) {
        return Err("ebook_incomplete_physical_catalog");
    }
    Ok(seen.len())
}

struct Start {
    title: String,
    section: usize,
    line: usize,
}

pub struct EbookCatalog {
    book: String,
    physical: usize,
    expected: Option<usize>,
    scanned: usize,
    starts: Vec<Start>,
}

impl EbookCatalog {
    pub fn from_book(book: &str, html: &str) -> Result<Self> {
        if !book_valid(book) {
            return Err("ebook_invalid_book");
        }
        let dom = checked_dom(html)?;
        Ok(Self {
            book: book.to_owned(),
            physical: sections(book, &dom)?,
            expected: declared_count(&dom)?,
            scanned: 0,
            starts: Vec::new(),
        })
    }

    pub fn next_url(&self) -> Option<String> {
        (self.scanned < self.physical).then(|| physical_url(&self.book, self.scanned + 1))
    }

    pub fn observe(&mut self, url: &str, html: &str) -> Result<()> {
        if self.next_url().as_deref() != Some(url) {
            return Err("ebook_unexpected_slice");
        }
        let section = self.scanned + 1;
        let mut pending = Vec::new();
        for (line, text) in lines(html)?.iter().enumerate() {
            let Some((n, title)) = heading(text) else {
                continue;
            };
            if n > MAX
                || n != self.starts.len() + pending.len() + 1
                || self.expected.is_some_and(|expected| n > expected)
            {
                return Err("ebook_unconfirmed_heading_sequence");
            }
            pending.push(Start {
                title,
                section,
                line,
            });
        }
        self.starts.extend(pending);
        self.scanned = section;
        Ok(())
    }

    pub fn finish(self) -> Result<Vec<TocEntry>> {
        if self.scanned != self.physical
            || self.starts.is_empty()
            || self.expected.is_some_and(|n| n != self.starts.len())
        {
            return Err("ebook_incomplete_logical_catalog");
        }
        self.starts
            .iter()
            .enumerate()
            .map(|(index, start)| {
                let end = self.starts.get(index + 1).map_or(self.physical, |next| {
                    if next.section > start.section && next.line == 0 {
                        next.section - 1
                    } else {
                        next.section
                    }
                });
                let plan = EbookChapter::new(&self.book, index + 1, start.section, end)?;
                Ok(TocEntry {
                    title: start.title.clone(),
                    url: plan.logical_url(),
                })
            })
            .collect()
    }
}

pub struct EbookChapter {
    book: String,
    chapter: usize,
    start: usize,
    end: usize,
}

impl EbookChapter {
    fn new(book: &str, chapter: usize, start: usize, end: usize) -> Result<Self> {
        if !book_valid(book)
            || chapter == 0
            || chapter > MAX
            || start == 0
            || end > MAX
            || end < start
            || end - start >= MAX_SPAN
        {
            return Err("ebook_invalid_logical_range");
        }
        Ok(Self {
            book: book.into(),
            chapter,
            start,
            end,
        })
    }

    /// The query fields are local logical identity; never sent to the server.
    pub fn parse(book: &str, url: &str) -> Result<Self> {
        let (physical, query) = url
            .split_once("?fc_chapter=")
            .ok_or("ebook_missing_identity")?;
        let (chapter, end) = query
            .split_once("&fc_end=")
            .ok_or("ebook_missing_identity")?;
        let chapter = number(chapter).ok_or("ebook_invalid_chapter")?;
        let start = section_number(book, physical).ok_or("ebook_invalid_slice")?;
        if physical != physical_url(book, start) {
            return Err("ebook_noncanonical_slice");
        }
        Self::new(
            book,
            chapter,
            start,
            number(end).ok_or("ebook_invalid_end")?,
        )
    }

    pub fn logical_url(&self) -> String {
        format!(
            "{}?fc_chapter={}&fc_end={}",
            physical_url(&self.book, self.start),
            self.chapter,
            self.end
        )
    }

    pub fn physical_urls(&self) -> Vec<String> {
        (self.start..=self.end)
            .map(|section| physical_url(&self.book, section))
            .collect()
    }

    pub fn section_text(&self, url: &str, html: &str, title: &str) -> Result<String> {
        let section = section_number(&self.book, url).ok_or("ebook_invalid_slice")?;
        if url != physical_url(&self.book, section) || !(self.start..=self.end).contains(&section) {
            return Err("ebook_unexpected_slice");
        }
        let rows = lines(html)?;
        let start = if section == self.start {
            let index = rows
                .iter()
                .position(|line| {
                    heading(line).is_some_and(|(n, heading)| n == self.chapter && heading == title)
                })
                .ok_or("ebook_missing_reviewed_heading")?;
            index + 1
        } else {
            0
        };
        let end = match rows[start..]
            .iter()
            .position(|line| heading(line).is_some())
        {
            Some(offset) => {
                let at = start + offset;
                if section != self.end
                    || heading(&rows[at]).map(|marker| marker.0) != Some(self.chapter + 1)
                {
                    return Err("ebook_changed_chapter_boundary");
                }
                at
            }
            None => rows.len(),
        };
        Ok(rows[start..end]
            .iter()
            .filter_map(|line| clean_line(line))
            .collect::<Vec<_>>()
            .join("\n"))
    }
}

fn clean_line(line: &str) -> Option<&str> {
    static COUNTER: OnceLock<Regex> = OnceLock::new();
    static GLUED: OnceLock<Regex> = OnceLock::new();
    if COUNTER
        .get_or_init(|| Regex::new(r"^\d{1,5}(?:\.\d{1,2})?$").unwrap())
        .is_match(line)
    {
        return None;
    }
    let line = GLUED
        .get_or_init(|| Regex::new(r"^\d{1,5}\s{2,}(.+)$").unwrap())
        .captures(line)
        .and_then(|cap| cap.get(1))
        .map_or(line, |m| m.as_str())
        .trim();
    (!line.is_empty()).then_some(line)
}

#[cfg(test)]
#[path = "ebook/tests.rs"]
mod tests;
