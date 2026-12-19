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
    if layout == "timotxt" {
        let prefix = format!("/{book}/");
        let id = file(href, &prefix, &[TIMO, "https://timotxt.com"])?;
        return digits(id).then(|| format!("{TIMO}{prefix}{id}.html"));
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

pub(super) fn parse(
    layout: &str,
    book: &str,
    dom: &Fragment,
    limit: usize,
) -> Result<Vec<TocEntry>, TocError> {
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
