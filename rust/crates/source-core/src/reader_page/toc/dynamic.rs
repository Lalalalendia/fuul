//! IXDZS dynamic TOCs must be positively complete, never just a latest slice.
use super::types::{digits, TocEntry, TocError};
use crate::html_dom::{Fragment, Kind};
use regex::Regex;
use std::{collections::BTreeMap, sync::OnceLock};

fn host(layout: &str) -> Result<&'static str, TocError> {
    match layout {
        "ixdzs8" => Ok("https://ixdzs8.com"),
        "ixdzs" => Ok("https://ixdzs.tw"),
        _ => Err(TocError::Unsupported),
    }
}

fn number(href: &str, origin: &str, book: &str) -> Option<usize> {
    let href = href.split(['?', '#']).next()?.trim();
    let prefix = format!("/read/{book}/");
    let file = if let Some(path) = href.strip_prefix(origin) {
        path.strip_prefix(prefix.as_str())?
    } else if href.starts_with('/') {
        href.strip_prefix(prefix.as_str())?
    } else {
        href
    };
    let raw = file.strip_prefix('p')?.strip_suffix(".html")?;
    if !digits(raw) {
        return None;
    }
    let n = raw.parse::<usize>().ok()?;
    (n > 0 && n.to_string() == raw).then_some(n)
}

fn service_title(title: &str) -> bool {
    [
        "立即阅读",
        "立即閱讀",
        "开始阅读",
        "開始閱讀",
        "继续阅读",
        "繼續閱讀",
        "返回目录",
        "返回目錄",
        "上一章",
        "下一章",
        "目录",
        "目錄",
    ]
    .contains(&title)
        || !title.chars().any(char::is_alphanumeric)
}

fn checked_dom(html: &str) -> Result<Fragment, TocError> {
    let dom = Fragment::new(html);
    if dom.first(dom.root(), &["title"]).is_some_and(|id| {
        let title = dom.text(id, " ").to_lowercase();
        [
            "just a moment",
            "verify you are human",
            "access verification required",
            "checking your browser",
        ]
        .iter()
        .any(|marker| title.contains(marker))
    }) {
        return Err(TocError::Verification);
    }
    Ok(dom)
}

fn candidates(
    layout: &str,
    book: &str,
    dom: &Fragment,
) -> Result<BTreeMap<usize, TocEntry>, TocError> {
    let origin = host(layout)?;
    if !digits(book) {
        return Err(TocError::Unsupported);
    }
    let mut rows = BTreeMap::new();
    for id in dom.order(dom.root()) {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[id].kind else {
            continue;
        };
        if tag != "a" {
            continue;
        }
        let Some(n) = attrs
            .get("href")
            .and_then(|href| number(href, origin, book))
        else {
            continue;
        };
        let title = dom.text(id, " ");
        if service_title(&title) {
            continue;
        }
        if n > 5000 {
            return Err(TocError::Limit);
        }
        let row = TocEntry {
            title,
            url: format!("{origin}/read/{book}/p{n}.html"),
        };
        if let Some(old) = rows.insert(n, row.clone()) {
            if old != row {
                return Err(TocError::ConflictingTitle);
            }
        }
    }
    Ok(rows)
}

/// Returns the visible highest page number and an independently declared count.
pub fn dynamic_catalog_bound(
    layout: &str,
    book: &str,
    html: &str,
) -> Result<(usize, usize), TocError> {
    static COUNT: OnceLock<Regex> = OnceLock::new();
    let dom = checked_dom(html)?;
    let rows = candidates(layout, book, &dom)?;
    let body = dom.text(dom.root(), " ");
    let counts = COUNT.get_or_init(|| {
        Regex::new(r"(?:共\s*([0-9]+)\s*章|章[节節][数數]\s*[:：]?\s*([0-9]+))").unwrap()
    });
    let declared = counts
        .captures_iter(&body)
        .filter_map(|m| m.get(1).or_else(|| m.get(2)))
        .filter_map(|m| m.as_str().parse::<usize>().ok())
        .max()
        .unwrap_or(0);
    if declared > 5000 {
        return Err(TocError::Limit);
    }
    Ok((rows.last_key_value().map_or(0, |(&n, _)| n), declared))
}

/// Completeness is relative to the highest independently observed page/count.
/// Missing first chapters, holes and conflicting duplicate URLs fail closed.
pub fn parse_dynamic_toc(
    layout: &str,
    book: &str,
    html: &str,
    expected: usize,
) -> Result<Vec<TocEntry>, TocError> {
    if expected == 0 || expected > 5000 {
        return Err(TocError::Limit);
    }
    let dom = checked_dom(html)?;
    let rows = candidates(layout, book, &dom)?;
    if rows.len() < expected || rows.keys().copied().ne(1..=rows.len()) {
        return Err(TocError::Unsupported);
    }
    Ok(rows.into_values().collect())
}

#[cfg(test)]
mod tests {
    use super::{dynamic_catalog_bound, parse_dynamic_toc};

    #[test]
    fn complete_catalogue_rejects_latest_slice_and_preserves_numbers() {
        let partial = "<p>共3章</p><a href='p3.html'>Third</a>";
        assert_eq!(dynamic_catalog_bound("ixdzs", "42", partial), Ok((3, 3)));
        assert!(parse_dynamic_toc("ixdzs", "42", partial, 3).is_err());
        let full = concat!(
            "<a href='p3.html'>Third</a><a href='p1.html'>立即閱讀</a>",
            "<a href='/read/42/p2.html'>Same</a><a href='p1.html'>Same</a>",
            "<a href='https://evil.test/read/42/p4.html'>Foreign</a>",
            "<a href='/read/43/p4.html'>Other book</a>"
        );
        let rows = parse_dynamic_toc("ixdzs", "42", full, 3).unwrap();
        assert_eq!(rows.len(), 3);
        assert!(rows[0].url.ends_with("/p1.html"));
        assert!(rows[2].url.ends_with("/p3.html"));
        assert_eq!(rows[0].title, rows[1].title);
        assert!(parse_dynamic_toc("ixdzs8", "42", full, 4).is_err());
        assert!(parse_dynamic_toc("ixdzs", "42", "<title>Just a moment</title>", 1).is_err());
    }
}
