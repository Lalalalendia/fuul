//! Shared extraction of visible, server-rendered catalogues and chapter bodies.
use super::super::types::{ReaderPage, TocEntry};
use super::{registry::Profile, route::ProfileBook};
use crate::html_dom::{Fragment, Kind};
use regex::Regex;
use std::{collections::BTreeMap, sync::OnceLock};

type Result<T> = std::result::Result<T, &'static str>;
const NEXT: &[&str] = &["下一页", "下一頁", "下页", "下頁", "Next page"];
const LOGICAL: &[&str] = &["下一章", "下一节", "下一節", "Next chapter"];
const NAV: &[&str] = &[
    "上一章",
    "上一页",
    "上一頁",
    "目录",
    "目錄",
    "返回目录",
    "返回目錄",
    "加入书签",
    "加入書籤",
];

pub(super) fn attr<'a>(kind: &'a Kind, name: &str) -> &'a str {
    match kind {
        Kind::Tag(_, attrs, _) => attrs.get(name).map(String::as_str).unwrap_or(""),
        _ => "",
    }
}

pub(super) fn selector(kind: &Kind, value: &str) -> bool {
    let Kind::Tag(tag, _, _) = kind else {
        return false;
    };
    if value.contains('[') || value.contains(':') {
        return false;
    }
    let end = value.find(['.', '#']).unwrap_or(value.len());
    let name = &value[..end];
    if !name.is_empty() && tag != name {
        return false;
    }
    let rest = &value[end..];
    if let Some(id) = rest.strip_prefix('#') {
        return attr(kind, "id") == id;
    }
    rest.split('.')
        .filter(|s| !s.is_empty())
        .all(|class| attr(kind, "class").split_whitespace().any(|s| s == class))
}

pub(super) fn hidden(kind: &Kind) -> bool {
    matches!(kind, Kind::Tag(_, attrs, _) if attrs.contains_key("hidden")
        || attrs.get("aria-hidden").is_some_and(|v| v == "true")
        || attrs.get("style").is_some_and(|s| s.replace(' ', "").to_lowercase().contains("display:none")))
}

fn active(kind: &Kind) -> bool {
    !hidden(kind)
        && !matches!(kind, Kind::Tag(_, attrs, _) if attrs.contains_key("disabled")
        || attrs.get("aria-disabled").is_some_and(|v| v == "true"))
}

pub(super) fn access(html: &str) -> Result<Fragment> {
    let dom = Fragment::new(html);
    if dom.first(dom.root(), &["title"]).is_some_and(|id| {
        let title = dom.text(id, " ").to_lowercase();
        [
            "access denied",
            "just a moment",
            "verify you are human",
            "checking your browser",
            "login required",
        ]
        .iter()
        .any(|s| title.contains(s))
    }) {
        return Err("profile_access_refused");
    }
    if dom.nodes.iter().any(|node| {
        !hidden(&node.kind)
            && [
                "#challenge-form",
                ".paywall-overlay",
                ".content-truncated-overlay",
                ".login-prompt",
            ]
            .iter()
            .any(|s| selector(&node.kind, s))
    }) {
        return Err("profile_access_restricted");
    }
    Ok(dom)
}

fn clean_dom(dom: &mut Fragment, profile: &Profile) {
    for node in &mut dom.nodes {
        let noise = [
            "script",
            "style",
            "noscript",
            "iframe",
            "nav",
            "header",
            "footer",
            "ins",
            ".ads",
            ".ad",
            ".advert",
            "#ad",
            ".banner",
            ".adsbygoogle",
            "#reportBtn",
        ]
        .iter()
        .any(|s| selector(&node.kind, s));
        let extended = profile.extended_ads
            && ["ads", "google_ads", "ad_"].iter().any(|s| {
                attr(&node.kind, "id").contains(s) || attr(&node.kind, "class").contains(s)
            });
        if noise || extended || hidden(&node.kind) {
            node.removed = true;
        }
    }
}

fn unique(dom: &Fragment, selectors: &[&str]) -> Result<usize> {
    let order = dom.order(dom.root());
    for candidate in selectors {
        let mut found = order
            .iter()
            .copied()
            .filter(|&i| selector(&dom.nodes[i].kind, candidate));
        if let Some(id) = found.next() {
            if found.next().is_some() {
                return Err("profile_ambiguous_container");
            }
            return Ok(id);
        }
    }
    Err("profile_missing_container")
}

fn normal(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn page_counter() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[（(]\s*(?:第\s*)?(\d+)\s*/\s*(\d+)\s*[页頁]?\s*[）)]").unwrap())
}

fn title(text: &str) -> String {
    normal(&page_counter().replace_all(text, ""))
}

fn clean_line(line: &str, expected: &str) -> bool {
    !line.is_empty()
        && title(line) != expected
        && !NAV.contains(&line)
        && !NEXT.contains(&line)
        && !LOGICAL.contains(&line)
        && !(line.starts_with(['（', '(']) && line.contains("本章未完"))
        && !line.starts_with("这章没有结束，请点击下一页继续阅读")
        && !page_counter()
            .find(line)
            .is_some_and(|m| m.as_str() == line)
}

/// All fifteen legacy profiles can be exercised on supplied HTML fixtures.
/// This is independent of permission to fetch or bind a live book.
pub fn parse_body(profile: &Profile, html: &str, expected: &str) -> Result<ReaderPage> {
    let mut dom = access(html)?;
    clean_dom(&mut dom, profile);
    let observed = title(&dom.text(unique(&dom, profile.titles)?, " "));
    let expected = title(expected);
    if observed.is_empty() || (!expected.is_empty() && observed != expected) {
        return Err("profile_chapter_title_changed");
    }
    let raw = dom.text(unique(&dom, profile.bodies)?, "\n");
    let body = raw
        .lines()
        .map(str::trim)
        .filter(|line| clean_line(line, &observed))
        .collect::<Vec<_>>()
        .join("\n");
    let count = body.chars().count();
    if count < 40 || body.len() > 2 * 1024 * 1024 {
        return Err("profile_empty_or_oversized_body");
    }
    let warning = if count < profile.minimum {
        format!("short chapter accepted: {count} < {}", profile.minimum)
    } else {
        String::new()
    };
    Ok(ReaderPage {
        title: observed,
        text: body,
        warning,
    })
}

fn catalog_root(dom: &Fragment) -> Result<usize> {
    unique(
        dom,
        &["#allchapter", "#tab_chapters", "ul.gustime", ".catalog"],
    )
}

fn incomplete_catalog(dom: &Fragment) -> bool {
    dom.order(dom.root()).into_iter().any(|id| {
        let kind = &dom.nodes[id].kind;
        active(kind)
            && (["#loadmore", "a.more-btn"]
                .iter()
                .any(|s| selector(kind, s))
                || selector(kind, "a") && NEXT.contains(&dom.text(id, " ").as_str()))
    })
}

pub fn catalog(book: &ProfileBook, html: &str) -> Result<Vec<TocEntry>> {
    if book.browser_only() {
        return Err("profile_visible_browser_required");
    }
    if matches!(book.domain(), "shubaowb.com" | "sudugu.org") {
        return Err("profile_paged_catalog_required");
    }
    let dom = access(html)?;
    if incomplete_catalog(&dom) {
        return Err("profile_catalog_requires_expansion");
    }
    let root = catalog_root(&dom)?;
    let mut seen = BTreeMap::new();
    let mut rows = Vec::new();
    for id in dom.order(root) {
        let kind = &dom.nodes[id].kind;
        if !selector(kind, "a") || hidden(kind) {
            continue;
        }
        let title = normal(&dom.text(id, " "));
        if title.is_empty()
            || NAV.contains(&title.as_str())
            || NEXT.contains(&title.as_str())
            || LOGICAL.contains(&title.as_str())
        {
            continue;
        }
        let href = attr(kind, "href");
        let url = book
            .resolve(&book.url(), href)
            .ok_or("profile_unconfirmed_catalog_link")?;
        if !book.logical(&url) {
            return Err("profile_nonlogical_catalog_link");
        }
        if let Some(old) = seen.get(&url) {
            if old != &title {
                return Err("profile_conflicting_title");
            }
            continue;
        }
        if rows.len() >= 5000 {
            return Err("profile_catalog_limit");
        }
        seen.insert(url.clone(), title.clone());
        rows.push(TocEntry { title, url });
    }
    if rows.is_empty() {
        Err("profile_empty_catalog")
    } else {
        Ok(rows)
    }
}

fn next_candidate(kind: &Kind, label: &str, profile: &Profile) -> bool {
    if !active(kind) || LOGICAL.contains(&label) {
        return false;
    }
    NEXT.contains(&label) || profile.next.iter().any(|s| selector(kind, s))
}

fn find_next(book: &ProfileBook, url: &str, dom: &Fragment) -> Result<Option<String>> {
    let (stem, ext, page) = book.parts(url).ok_or("profile_invalid_chapter")?;
    let mut found = None;
    for id in dom.order(dom.root()) {
        let kind = &dom.nodes[id].kind;
        if !selector(kind, "a") || !next_candidate(kind, &dom.text(id, " "), book.spec()) {
            continue;
        }
        let target = book
            .resolve(url, attr(kind, "href"))
            .ok_or("profile_unconfirmed_continuation")?;
        if book.parts(&target) != Some((stem, ext, page + 1)) {
            return Err("profile_continuation_crosses_chapter");
        }
        if found.as_ref().is_some_and(|old| old != &target) {
            return Err("profile_ambiguous_continuation");
        }
        found = Some(target);
    }
    Ok(found)
}

fn check_counter(text: &str, page: usize, maximum: usize, has_next: bool) -> Result<()> {
    for cap in page_counter().captures_iter(text) {
        let current = cap[1]
            .parse::<usize>()
            .map_err(|_| "profile_invalid_page_count")?;
        let total = cap[2]
            .parse::<usize>()
            .map_err(|_| "profile_invalid_page_count")?;
        if current != page || total < page || total > maximum || has_next != (page < total) {
            return Err("profile_incomplete_page_sequence");
        }
    }
    if !has_next
        && (text.contains("本章未完") || text.contains("这章没有结束，请点击下一页继续阅读"))
    {
        return Err("profile_missing_continuation");
    }
    Ok(())
}

pub fn continuation(book: &ProfileBook, url: &str, html: &str) -> Result<Option<String>> {
    let (_, _, page) = book.parts(url).ok_or("profile_invalid_chapter")?;
    let dom = access(html)?;
    let next = find_next(book, url, &dom)?;
    check_counter(
        &dom.text(dom.root(), " "),
        page,
        book.spec().pages,
        next.is_some(),
    )?;
    Ok(next)
}
