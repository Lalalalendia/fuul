//! Server-rendered, single-directory catalogue profiles.
use super::types::{digits, slug, TocEntry, TocError};
use crate::html_dom::{Fragment, Kind};
use std::collections::BTreeMap;

const TIMO: &str = "https://www.timotxt.com";
const QUANBEN: &str = "https://quanben-xiaoshuo.com";

fn path<'a>(href: &'a str, hosts: &[&str]) -> Option<&'a str> {
    let href = href.split(['?', '#']).next()?.trim().trim_end_matches('/');
    if href.starts_with('/') && !href.starts_with("//") {
        return Some(href);
    }
    for host in hosts {
        if let Some(value) = href.strip_prefix(*host) {
            return value.starts_with('/').then_some(value);
        }
    }
    // A filename relative to the selected directory is valid; paths, URLs,
    // percent escapes and traversal are not admitted by the caller.
    Some(href)
}

fn file<'a>(href: &'a str, prefix: &str, hosts: &[&str]) -> Option<&'a str> {
    let path = path(href, hosts)?;
    if path.starts_with('/') {
        path.strip_prefix(prefix)?.strip_suffix(".html")
    } else {
        path.strip_suffix(".html")
    }
}

fn chapter_url(layout: &str, book: &str, href: &str) -> Option<String> {
    let numeric = match layout {
        "timotxt" => Some((TIMO, "https://timotxt.com", format!("/{book}/"))),
        "nana" => Some((
            "https://www.nana00.com",
            "https://nana00.com",
            format!("/{book}/"),
        )),
        "ttks" => Some((
            "https://ttks.tw",
            "https://www.ttks.tw",
            format!("/novel/chapters/{book}/"),
        )),
        _ => None,
    };
    if let Some((host, alternate, prefix)) = numeric {
        let id = file(href, &prefix, &[host, alternate])?;
        return digits(id).then(|| format!("{host}{prefix}{id}.html"));
    }
    let prefix = format!("/n/{book}/");
    let id = file(
        href,
        &prefix,
        &[QUANBEN, "https://www.quanben-xiaoshuo.com"],
    )?;
    if !slug(id)
        || ["xiaoshuo", "index", "list", "catalog", "catalogue"]
            .iter()
            .any(|reserved| id.eq_ignore_ascii_case(reserved))
    {
        return None;
    }
    Some(format!("{QUANBEN}{prefix}{id}.html"))
}

fn heading_start(layout: &str, dom: &Fragment) -> Option<usize> {
    let markers: &[&str] = if layout == "ttks" {
        &["全部章節", "全部章节"]
    } else {
        &["正文"]
    };
    dom.order(dom.root()).into_iter().find(|&id| {
        let Kind::Tag(tag, _, _) = &dom.nodes[id].kind else {
            return false;
        };
        if !matches!(
            tag.as_str(),
            "h1" | "h2" | "h3" | "h4" | "h5" | "h6" | "dt" | "strong" | "b"
        ) {
            return false;
        }
        let text = dom.text(id, " ");
        text.chars().count() <= 100 && markers.iter().any(|marker| text.contains(marker))
    })
}

fn order_number(row: &TocEntry) -> u128 {
    row.url
        .rsplit('/')
        .next()
        .and_then(|file| file.strip_suffix(".html"))
        .and_then(|id| id.parse::<u128>().ok())
        .unwrap_or(0)
}

fn ordered_catalog(
    layout: &str,
    book: &str,
    dom: &Fragment,
    limit: usize,
) -> Result<Vec<TocEntry>, TocError> {
    let start = heading_start(layout, dom);
    let mut rows = BTreeMap::new();
    for (position, id) in dom.order(dom.root()).into_iter().enumerate() {
        if start.is_some_and(|start| id <= start) {
            continue;
        }
        let Kind::Tag(tag, attrs, _) = &dom.nodes[id].kind else {
            continue;
        };
        if tag != "a" {
            continue;
        }
        let Some(url) = attrs
            .get("href")
            .and_then(|href| chapter_url(layout, book, href))
        else {
            continue;
        };
        let title = dom.text(id, " ");
        if title.trim().is_empty() {
            continue;
        }
        if let Some((_, old_title)) = rows.get(&url) {
            if start.is_some() && old_title != &title {
                return Err(TocError::ConflictingTitle);
            }
            if start.is_some() {
                continue;
            }
        }
        rows.insert(url, (position, title));
        if rows.len() > limit {
            return Err(TocError::Limit);
        }
    }
    let mut rows = rows
        .into_iter()
        .map(|(url, (pos, title))| (pos, TocEntry { title, url }))
        .collect::<Vec<_>>();
    if rows.is_empty() {
        return Err(TocError::Empty);
    }
    rows.sort_by_key(|(pos, row)| {
        if start.is_none() && layout == "nana" {
            (order_number(row), *pos)
        } else {
            (*pos as u128, *pos)
        }
    });
    Ok(rows.into_iter().map(|(_, row)| row).collect())
}

pub(super) fn parse(
    layout: &str,
    book: &str,
    dom: &Fragment,
    limit: usize,
) -> Result<Vec<TocEntry>, TocError> {
    if matches!(layout, "nana" | "ttks") {
        return ordered_catalog(layout, book, dom, limit);
    }
    let mut rows = Vec::new();
    let mut seen = BTreeMap::new();
    for id in dom.order(dom.root()) {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[id].kind else {
            continue;
        };
        if tag != "a" {
            continue;
        }
        let Some(url) = attrs
            .get("href")
            .and_then(|href| chapter_url(layout, book, href))
        else {
            continue;
        };
        let title = dom.text(id, " ");
        if title.trim().is_empty() {
            continue;
        }
        if let Some(previous) = seen.get(&url) {
            if previous != &title {
                return Err(TocError::ConflictingTitle);
            }
            continue;
        }
        if rows.len() == limit {
            return Err(TocError::Limit);
        }
        seen.insert(url.clone(), title.clone());
        rows.push(TocEntry { title, url });
    }
    if rows.is_empty() {
        return Err(TocError::Empty);
    }
    if layout == "timotxt" {
        rows.sort_by_key(|row| {
            row.url
                .rsplit('/')
                .next()
                .and_then(|file| file.strip_suffix(".html"))
                .and_then(|id| id.parse::<u128>().ok())
                .unwrap_or(0)
        });
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use crate::reader_page::{parse_toc, TocError};

    #[test]
    fn nana_and_ttks_prefer_full_catalogue_and_preserve_notices() {
        let nana = "<a href='9.html'>Latest</a><h2>正文</h2><a href='2.html'>序章</a><a href='9.html'>Nine</a><a href='9_2.html'>Part</a><a href='/xs43/1.html'>Other</a>";
        let rows = parse_toc("nana", "xs42", nana, 10).unwrap();
        assert_eq!(
            rows.iter().map(|r| r.title.as_str()).collect::<Vec<_>>(),
            vec!["序章", "Nine"]
        );
        let ttks = "<a href='9.html'>Latest</a><h2>全部章節</h2><a href='7.html'>Notice</a><a href='2.html'>序章</a><a href='9.html'>Nine</a>";
        let rows = parse_toc("ttks", "book-42", ttks, 10).unwrap();
        assert_eq!(
            rows.iter().map(|r| r.title.as_str()).collect::<Vec<_>>(),
            vec!["Notice", "序章", "Nine"]
        );
        let fallback = "<a href='9.html'>Nine</a><a href='2.html'>Two</a><a href='9.html'>Nine</a>";
        let rows = parse_toc("ttks", "book-42", fallback, 10).unwrap();
        assert_eq!(rows[0].title, "Two");
        assert_eq!(rows[1].title, "Nine");
    }

    #[test]
    fn timotxt_orders_numerically_and_never_admits_foreign_links() {
        let html = concat!(
            "<a href='/42/10.html'>Ten</a><a href='2.html'>Two</a>",
            "<a href='https://timotxt.com/42/2.html?q=1'>Two</a>",
            "<a href='https://evil.test/42/3.html'>Foreign</a>",
            "<a href='/43/3.html'>Other book</a><a href='/42/dir'>TOC</a>"
        );
        let rows = parse_toc("timotxt", "42", html, 10).unwrap();
        assert_eq!(rows.len(), 2);
        assert!(rows[0].url.ends_with("/2.html"));
        assert!(rows[1].url.ends_with("/10.html"));
        assert_eq!(parse_toc("timotxt", "42", html, 1), Err(TocError::Limit));
    }

    #[test]
    fn quanben_preserves_prologue_extras_and_order_with_exact_slug() {
        let html = concat!(
            "<a href='prologue.html'>序章</a><a href='/n/a-book/9.html'>Same</a>",
            "<a href='2.html'>Same</a><a href='extra_1.html'>番外</a>",
            "<a href='xiaoshuo.html'>目錄</a><a href='INDEX.html'>Index</a>",
            "<a href='/n/other/3.html'>Other</a>",
            "<a href='https://quanben-xiaoshuo.com.evil.test/n/a-book/4.html'>Bad</a>"
        );
        let rows = parse_toc("quanben", "a-book", html, 10).unwrap();
        assert_eq!(rows.len(), 4);
        assert_eq!(rows[0].title, "序章");
        assert!(rows[1].url.ends_with("/9.html"));
        assert!(rows[2].url.ends_with("/2.html"));
        assert!(rows[3].url.ends_with("/extra_1.html"));
        assert!(parse_toc("quanben", "../a-book", html, 10).is_err());
        let conflict = "<a href='1.html'>A</a><a href='1.html'>B</a>";
        assert_eq!(
            parse_toc("quanben", "a-book", conflict, 10),
            Err(TocError::ConflictingTitle)
        );
    }
}
