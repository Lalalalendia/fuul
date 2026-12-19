//! Site-owned TOC order rules for static multipart readers.
use super::types::{digits, TocEntry, TocError};
use crate::html_dom::{Fragment, Kind};
use std::collections::BTreeMap;

const GREAT: &str = "https://www.greatlyname.com";
const QIDIY: &str = "https://www.qidiy.com";

fn path<'a>(href: &'a str, host: &str, bare: &str) -> Option<&'a str> {
    let href = href.split(['?', '#']).next()?.trim();
    if href.starts_with('/') && !href.starts_with("//") {
        return Some(href);
    }
    href.strip_prefix(host)
        .or_else(|| href.strip_prefix(bare))
        .filter(|value| value.starts_with('/'))
}

fn chapter_url(href: &str, host: &str, book: &str, prefix: &str) -> Option<String> {
    let bare = host.replace("://www.", "://");
    let path = path(href, host, &bare)?.trim_end_matches('/');
    let (book_id, file) = path.strip_prefix(prefix)?.split_once('/')?;
    let chapter = file.strip_suffix(".html")?;
    if book_id != book || !digits(chapter) {
        return None;
    }
    Some(format!("{host}{prefix}{book_id}/{chapter}.html"))
}

fn verification(dom: &Fragment) -> bool {
    dom.first(dom.root(), &["title"]).is_some_and(|id| {
        let title = dom.text(id, " ").to_lowercase();
        [
            "just a moment",
            "verify you are human",
            "access verification required",
            "checking your browser",
        ]
        .iter()
        .any(|marker| title.contains(marker))
    })
}

pub(super) fn greatlyname(
    dom: &Fragment,
    book: &str,
    limit: usize,
) -> Result<Vec<TocEntry>, TocError> {
    // Latest chapters appear first in reverse order. Last occurrences belong to
    // the complete catalogue; never take the first duplicate as chapter order.
    let mut last = BTreeMap::new();
    for (position, id) in dom.order(dom.root()).into_iter().enumerate() {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[id].kind else {
            continue;
        };
        if tag != "a" {
            continue;
        }
        let Some(url) = attrs
            .get("href")
            .and_then(|href| chapter_url(href, GREAT, book, "/shu/"))
        else {
            continue;
        };
        let title = dom.text(id, " ");
        if title.trim().is_empty() {
            continue;
        }
        last.insert(url.clone(), (position, TocEntry { title, url }));
    }
    if last.is_empty() {
        return Err(TocError::Empty);
    }
    if last.len() > limit {
        return Err(TocError::Limit);
    }
    let mut rows = last.into_values().collect::<Vec<_>>();
    rows.sort_by_key(|row| row.0);
    Ok(rows.into_iter().map(|row| row.1).collect())
}

fn class(kind: &Kind, value: &str) -> bool {
    matches!(kind, Kind::Tag(_, attrs, _) if attrs.get("class").is_some_and(|s| s.split_whitespace().any(|c| c == value)))
}

fn has_ancestor(dom: &Fragment, id: usize, value: &str) -> bool {
    let mut parent = dom.nodes[id].parent;
    while let Some(node) = parent {
        if class(&dom.nodes[node].kind, value) {
            return true;
        }
        parent = dom.nodes[node].parent;
    }
    false
}

fn qidiy_box(dom: &Fragment) -> Option<usize> {
    let order = dom.order(dom.root());
    for id in order.iter().copied() {
        if !class(&dom.nodes[id].kind, "layout-tit")
            || !has_ancestor(dom, id, "row-section")
            || !dom.text(id, " ").contains("正文")
        {
            continue;
        }
        let parent = dom.nodes[id].parent?;
        if let Some(box_id) = dom.nodes[parent]
            .children
            .iter()
            .copied()
            .skip_while(|&child| child != id)
            .skip(1)
            .find(|&child| class(&dom.nodes[child].kind, "section-box"))
        {
            return Some(box_id);
        }
    }
    let boxes = order
        .into_iter()
        .filter(|&id| {
            class(&dom.nodes[id].kind, "section-box") && has_ancestor(dom, id, "row-section")
        })
        .collect::<Vec<_>>();
    // A lone unknown box could be the latest-chapter slice.
    if boxes.len() >= 2 {
        boxes.last().copied()
    } else {
        None
    }
}

pub(super) fn qidiy_page(
    dom: &Fragment,
    book: &str,
    limit: usize,
) -> Result<Vec<TocEntry>, TocError> {
    if verification(dom) {
        return Err(TocError::Verification);
    }
    let root = qidiy_box(dom).ok_or(TocError::Empty)?;
    let mut rows = Vec::new();
    let mut seen = BTreeMap::new();
    for id in dom.order(root) {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[id].kind else {
            continue;
        };
        if tag != "a" {
            continue;
        }
        let Some(url) = attrs
            .get("href")
            .and_then(|href| chapter_url(href, QIDIY, book, "/book/"))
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
        Err(TocError::Empty)
    } else {
        Ok(rows)
    }
}

fn catalogue_number(href: &str, book: &str) -> Option<usize> {
    let path = path(href, QIDIY, "https://qidiy.com")?
        .strip_prefix("/book/")?
        .trim_end_matches('/');
    if path == book {
        return Some(1);
    }
    let (id, number) = path.split_once('_')?;
    if id != book || !digits(number) {
        return None;
    }
    let page = number.parse::<usize>().ok()?;
    (page > 1 && page <= 100).then_some(page)
}

pub(super) fn catalog_urls(dom: &Fragment, book: &str) -> Result<Vec<String>, TocError> {
    if verification(dom) {
        return Err(TocError::Verification);
    }
    let mut numbers = std::collections::BTreeSet::new();
    let mut selectors = 0;
    for id in dom.order(dom.root()) {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[id].kind else {
            continue;
        };
        if tag != "select" || attrs.get("name").map(String::as_str) != Some("pageselect") {
            continue;
        }
        selectors += 1;
        for option in dom.order(id) {
            let Kind::Tag(tag, attrs, _) = &dom.nodes[option].kind else {
                continue;
            };
            if tag != "option" {
                continue;
            }
            let href = attrs.get("value").ok_or(TocError::Unsupported)?;
            numbers.insert(catalogue_number(href, book).ok_or(TocError::Unsupported)?);
        }
    }
    if selectors == 0 {
        numbers.insert(1);
    }
    if numbers.is_empty() || numbers.iter().copied().ne(1..=numbers.len()) {
        return Err(TocError::Unsupported);
    }
    Ok(numbers
        .into_iter()
        .map(|page| {
            if page == 1 {
                format!("{QIDIY}/book/{book}/")
            } else {
                format!("{QIDIY}/book/{book}_{page}/")
            }
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use crate::reader_page::{assemble_catalog, parse_toc};

    #[test]
    fn greatlyname_uses_last_catalogue_occurrence() {
        let html = concat!(
            "<a href='/shu/9/3.html'>Latest</a><a href='/shu/9/2.html'>Latest two</a>",
            "<a href='/shu/9/1.html'>One</a><a href='/shu/9/2.html'>Two</a>",
            "<a href='/shu/9/3.html'>Three</a><a href='/shu/9/3_2.html'>Page</a>"
        );
        let rows = parse_toc("greatlyname", "9", html, 10).unwrap();
        assert_eq!(
            rows.iter()
                .map(|row| row.title.as_str())
                .collect::<Vec<_>>(),
            vec!["One", "Two", "Three"]
        );
    }

    #[test]
    fn qidiy_catalogue_requires_every_advertised_page() {
        let select = "<select name='pageselect'><option value='/book/9/'>1</option><option value='/book/9_2/'>2</option></select>";
        let page = |id| {
            format!("{select}<div class='row-section'><div class='section-box'><a href='/book/9/99.html'>Latest</a></div><h2 class='layout-tit'>正文</h2><div class='section-box'><a href='/book/9/{id}.html'>Chapter</a></div></div>")
        };
        let one = page(1);
        let two = page(2);
        let pages = [
            ("https://www.qidiy.com/book/9/", one.as_str()),
            ("https://www.qidiy.com/book/9_2/", two.as_str()),
        ];
        assert!(parse_toc("qidiy", "9", &one, 10).is_err());
        assert!(assemble_catalog("9", &pages[..1], 10).is_err());
        let rows = assemble_catalog("9", &pages, 10).unwrap();
        assert_eq!(rows.len(), 2);
        assert!(rows[0].url.ends_with("/1.html"));
        assert!(rows[1].url.ends_with("/2.html"));
    }
}
