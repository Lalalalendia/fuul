//! Read-only TOC candidate for known chapter URL shapes. No fetching or writes.
mod directory;
mod dynamic;
pub mod profile_reader;
mod serial;
mod types;
mod xq;
use crate::html_dom::{Fragment, Kind};
use crate::text_whitespace::trim;
pub use dynamic::{dynamic_catalog_bound, parse_dynamic_toc};
use std::collections::BTreeMap;
use types::{digits, slug};
pub use types::{ReaderPage, TocEntry, TocError};
pub(super) use xq::{
    clean_body as xq_clean_body, continuation as xq_continuation,
    first_physical as xq_first_physical, title_matches as xq_title_matches,
};
pub use xq::{xq_logical_chapter, XqCatalog};

fn origin(layout: &str) -> Option<&'static str> {
    match layout {
        "69shuba" => Some("https://www.69shuba.com"),
        "101kanshu" => Some("https://101kanshu.com"),
        "101kks" => Some("https://101kks.com"),
        "twkan" => Some("https://twkan.com"),
        "twbook" => Some("https://www.twbook.cc"),
        _ => None,
    }
}

// Intentionally limited to reviewed absolute or root-relative chapter links.
// A cross-book or foreign chapter link cannot be merged into this catalogue.
fn twbook_url(href: &str, book: &str) -> Result<Option<String>, TocError> {
    let raw = href
        .split(['?', '#'])
        .next()
        .unwrap_or("")
        .trim_end_matches('/');
    let path = [
        "https://www.twbook.cc",
        "https://twbook.cc",
        "//www.twbook.cc",
        "//twbook.cc",
    ]
    .iter()
    .find_map(|host| raw.strip_prefix(*host));
    let owned;
    let path = if let Some(path) = path {
        path
    } else if raw.starts_with('/') && !raw.starts_with("//") {
        raw
    } else if raw.strip_suffix(".html").is_some_and(digits) {
        owned = format!("/{book}/{raw}");
        &owned
    } else {
        return Ok(None);
    };
    let Some((id, file)) = path.strip_prefix('/').and_then(|p| p.split_once('/')) else {
        return Ok(None);
    };
    let Some(chapter) = file.strip_suffix(".html").filter(|id| digits(id)) else {
        return Ok(None);
    };
    if id != book {
        return if digits(id) {
            Err(TocError::ForeignChapter)
        } else {
            Ok(None)
        };
    }
    Ok(Some(format!("https://www.twbook.cc/{book}/{chapter}.html")))
}

fn chapter_url(href: &str, host: &str, book: &str) -> Result<Option<String>, TocError> {
    if host == "https://www.twbook.cc" {
        return twbook_url(href, book);
    }
    let alias = (host == "https://twkan.com").then_some("https://www.twkan.com");
    let path = if let Some(path) = href
        .strip_prefix(host)
        .or_else(|| alias.and_then(|alternate| href.strip_prefix(alternate)))
    {
        path
    } else if href.starts_with('/') && !href.starts_with("//") {
        href
    } else if href.contains("/txt/") {
        return Err(TocError::ForeignChapter);
    } else {
        return Ok(None);
    };
    let Some(rest) = path.strip_prefix("/txt/") else {
        return Ok(None);
    };
    let (book_id, file) = rest.split_once('/').ok_or(TocError::Unsupported)?;
    let id = file
        .strip_suffix(".html")
        .or_else(|| file.strip_suffix(".htm"))
        .ok_or(TocError::Unsupported)?;
    if book_id != book {
        return Err(TocError::ForeignChapter);
    }
    if !digits(id) {
        return Err(TocError::Unsupported);
    }
    Ok(Some(format!("{host}{path}")))
}

fn li_has_number(dom: &Fragment, id: usize) -> bool {
    let Some(li) = dom.parent_named(id, |tag| tag == "li") else {
        return false;
    };
    matches!(&dom.nodes[li].kind, Kind::Tag(_, attrs, _) if attrs.contains_key("data-num"))
}

fn inside_qustime(dom: &Fragment, id: usize) -> bool {
    let mut parent = dom.nodes[id].parent;
    while let Some(node) = parent {
        if let Kind::Tag(_, attrs, _) = &dom.nodes[node].kind {
            if attrs
                .get("class")
                .is_some_and(|s| s.split_whitespace().any(|c| c == "qustime"))
            {
                return dom.parent_named(id, |tag| tag == "li").is_some();
            }
        }
        parent = dom.nodes[node].parent;
    }
    false
}

fn eligible(dom: &Fragment, id: usize, layout: &str, pass: usize) -> bool {
    match layout {
        "69shuba" if pass == 0 => li_has_number(dom, id),
        "69shuba" => inside_qustime(dom, id),
        "101kanshu" if pass == 0 => dom.parent_named(id, |tag| tag == "li").is_some(),
        "twkan" => dom.parent_named(id, |tag| tag == "li").is_some(),
        _ => true,
    }
}

fn collect(
    dom: &Fragment,
    layout: &str,
    book: &str,
    host: &str,
    pass: usize,
    limit: usize,
) -> Result<Vec<TocEntry>, TocError> {
    let mut rows = Vec::new();
    let mut seen: BTreeMap<String, String> = BTreeMap::new();
    for id in dom.order(dom.root()) {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[id].kind else {
            continue;
        };
        if tag != "a" || !eligible(dom, id, layout, pass) {
            continue;
        }
        let Some(href) = attrs.get("href") else {
            continue;
        };
        let Some(url) = chapter_url(trim(href), host, book)? else {
            continue;
        };
        let title = dom.text(id, " ");
        if title.is_empty() {
            return Err(TocError::Unsupported);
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
    if layout == "twbook" {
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

fn valid_book(layout: &str, book: &str) -> bool {
    match layout {
        "quanben" | "ttks" => slug(book),
        "nana" => book.strip_prefix("xs").is_some_and(digits),
        _ => digits(book),
    }
}

/// Preserve DOM order and repeated titles at distinct chapter URLs. Refuse an
/// empty, conflicting, cross-book or truncated catalogue; never interpret an
/// empty observation as deletion of previously saved chapters.
pub fn parse_toc(
    layout: &str,
    book: &str,
    html: &str,
    limit: usize,
) -> Result<Vec<TocEntry>, TocError> {
    if !valid_book(layout, book) || limit == 0 || limit > 5000 {
        return Err(TocError::Limit);
    }
    let dom = Fragment::new(html);
    if let Some(node) = dom.first(dom.root(), &["title"]) {
        let title = dom.text(node, " ").to_lowercase();
        if title.contains("access verification required")
            || title.contains("just a moment")
            || title.contains("verify you are human")
            || title.contains("checking your browser")
        {
            return Err(TocError::Verification);
        }
    }
    if matches!(layout, "timotxt" | "quanben" | "nana" | "ttks") {
        return directory::parse(layout, book, &dom, limit);
    }
    if layout == "greatlyname" {
        return serial::greatlyname(&dom, book, limit);
    }
    if layout == "qidiy" {
        let urls = catalog_urls(book, html)?;
        if urls.len() != 1 {
            return Err(TocError::Unsupported);
        }
        return serial::qidiy_page(&dom, book, limit);
    }
    let host = origin(layout).ok_or(TocError::Unsupported)?;
    for pass in 0..2 {
        let rows = collect(&dom, layout, book, host, pass, limit)?;
        if !rows.is_empty() {
            return Ok(rows);
        }
    }
    Err(TocError::Empty)
}

/// Positively identify every static catalogue page, in order.
pub fn catalog_urls(book: &str, html: &str) -> Result<Vec<String>, TocError> {
    if !digits(book) {
        return Err(TocError::Unsupported);
    }
    serial::catalog_urls(&Fragment::new(html), book)
}

/// Require exactly the complete catalogue page sequence from the first page.
/// A missing page, conflict or truncated response never becomes a valid TOC.
pub fn assemble_catalog(
    book: &str,
    pages: &[(&str, &str)],
    limit: usize,
) -> Result<Vec<TocEntry>, TocError> {
    if !digits(book) || limit == 0 || limit > 5000 {
        return Err(TocError::Limit);
    }
    let (_, first) = pages.first().ok_or(TocError::Empty)?;
    let urls = catalog_urls(book, first)?;
    if urls.len() != pages.len() {
        return Err(TocError::Unsupported);
    }
    let mut rows = Vec::new();
    let mut seen = BTreeMap::new();
    for (&(url, html), expected) in pages.iter().zip(&urls) {
        if url != expected || catalog_urls(book, html)? != urls {
            return Err(TocError::Unsupported);
        }
        for row in serial::qidiy_page(&Fragment::new(html), book, limit)? {
            if let Some(title) = seen.get(&row.url) {
                if title != &row.title {
                    return Err(TocError::ConflictingTitle);
                }
                continue;
            }
            if rows.len() == limit {
                return Err(TocError::Limit);
            }
            seen.insert(row.url.clone(), row.title.clone());
            rows.push(row);
        }
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::{parse_toc, TocError};

    #[test]
    fn distinct_urls_keep_equal_titles_and_original_order() {
        let html = concat!(
            "<ul><li><a href='/txt/123/9.html'>Same</a></li>",
            "<li><a href='/txt/123/2.html'>Same</a></li>",
            "<li><a href='/txt/123/9.html'>Same</a></li></ul>"
        );
        let rows = parse_toc("101kanshu", "123", html, 10).unwrap();
        assert_eq!(rows.len(), 2);
        assert!(rows[0].url.ends_with("/9.html"));
        assert!(rows[1].url.ends_with("/2.html"));
        assert_eq!(rows[0].title, rows[1].title);
        assert_eq!(parse_toc("101kanshu", "123", html, 1), Err(TocError::Limit));
    }

    #[test]
    fn restored_toc_routes_preserve_site_order_and_scope() {
        let kan = concat!(
            "<ul><li><a href='/txt/123/9.html'>A</a></li>",
            "<li><a href='https://www.twkan.com/txt/123/2.html'>B</a></li></ul>"
        );
        let rows = parse_toc("twkan", "123", kan, 10).unwrap();
        assert_eq!(rows[0].url, "https://twkan.com/txt/123/9.html");
        assert_eq!(rows[1].url, "https://twkan.com/txt/123/2.html");
        let book = concat!(
            "<a href='/123/10.html'>B</a><a href='2.html'>A</a>",
            "<a href='https://twbook.cc/123/2.html?ref=toc'>A</a>"
        );
        let rows = parse_toc("twbook", "123", book, 10).unwrap();
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[0].url, "https://www.twbook.cc/123/2.html");
        assert_eq!(rows[1].url, "https://www.twbook.cc/123/10.html");
        assert_eq!(
            parse_toc("twbook", "123", "<a href='/124/2.html'>X</a>", 10),
            Err(TocError::ForeignChapter)
        );
    }

    #[test]
    fn never_accept_unconfirmed_or_cross_book_catalogue() {
        let html = "<a href='/txt/124/2.html'>Other book</a>";
        assert_eq!(
            parse_toc("101kks", "123", html, 10),
            Err(TocError::ForeignChapter)
        );
        assert_eq!(
            parse_toc("101kks", "123", "<title>Just a moment</title>", 10),
            Err(TocError::Verification)
        );
        assert_eq!(
            parse_toc("101kks", "123", "<p>No catalogue</p>", 10),
            Err(TocError::Empty)
        );
    }
}
