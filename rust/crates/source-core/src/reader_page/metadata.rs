//! Offline book-card metadata for supported source layouts.
use crate::html_dom::{Fragment, Kind};
use crate::text_whitespace::{py_space, trim};
use crate::translation_unicode::casefold;
use regex::Regex;
use std::{collections::BTreeSet, sync::OnceLock};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BookMetadata {
    pub title: String,
    pub chapter_count: u64,
    pub tags: Vec<String>,
    pub status: &'static str,
}

impl BookMetadata {
    fn unavailable(status: &'static str) -> Self {
        Self {
            title: String::new(),
            chapter_count: 0,
            tags: Vec::new(),
            status,
        }
    }

    pub fn exists(&self) -> bool {
        self.status == "ok" && !self.title.is_empty()
    }
}

fn property(dom: &Fragment, key: &str, value: &str) -> Option<String> {
    dom.order(dom.root()).into_iter().find_map(|id| {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[id].kind else {
            return None;
        };
        if tag == "meta" && attrs.get(key).is_some_and(|s| s == value) {
            attrs.get("content").map(|s| trim(s).to_owned())
        } else {
            None
        }
    })
}

fn clean_title(raw: &str) -> String {
    let collapsed = raw.split_whitespace().collect::<Vec<_>>().join(" ");
    trim(collapsed.split(['-', '|', '_']).next().unwrap_or("")).to_owned()
}

fn title(dom: &Fragment) -> String {
    for tag in ["h1"] {
        if let Some(id) = dom.first(dom.root(), &[tag]) {
            let value = clean_title(&dom.text(id, " "));
            if !value.is_empty() {
                return value;
            }
        }
    }
    for key in ["og:novel:book_name", "og:title"] {
        if let Some(raw) = property(dom, "property", key) {
            let value = clean_title(&raw);
            if !value.is_empty() {
                return value;
            }
        }
    }
    dom.first(dom.root(), &["title"])
        .map(|id| clean_title(&dom.text(id, " ")))
        .unwrap_or_default()
}

fn chapter_count(dom: &Fragment) -> u64 {
    static PATTERNS: OnceLock<Vec<Regex>> = OnceLock::new();
    let raw = dom.text(dom.root(), " ");
    let patterns = PATTERNS.get_or_init(|| {
        [
            r"共\s*(\d+)\s*章",
            r"最新章节.*?第\s*(\d+)\s*章",
            r"章节数[:：]?\s*(\d+)",
            r"(\d+)\s*章节数",
            r"(?i)chapters?\s*[:：]?\s*(\d+)",
            r"第\s*(\d+)\s*章",
        ]
        .iter()
        .map(|pattern| Regex::new(pattern).unwrap())
        .collect()
    });
    for pattern in &patterns[..5] {
        if let Some(count) = pattern
            .captures(&raw)
            .and_then(|c| c[1].parse::<u64>().ok())
        {
            return count;
        }
    }
    dom.order(dom.root())
        .into_iter()
        .filter(|&id| matches!(&dom.nodes[id].kind, Kind::Tag(tag, _, _) if tag == "a"))
        .filter_map(|id| {
            let raw = dom.text(id, " ");
            patterns[5]
                .captures(&raw)
                .and_then(|c| c[1].parse::<u64>().ok())
        })
        .max()
        .unwrap_or(0)
}

fn tag_parent(dom: &Fragment, id: usize, selector: &str) -> bool {
    let mut parent = dom.nodes[id].parent;
    while let Some(node) = parent {
        if let Kind::Tag(tag, attrs, _) = &dom.nodes[node].kind {
            let found = match selector {
                "#tagul" => attrs.get("id").is_some_and(|s| s == "tagul"),
                "#infotag" => attrs.get("id").is_some_and(|s| s == "infotag"),
                "ul.tagul" | ".tagul" => {
                    (selector != "ul.tagul" || tag == "ul")
                        && attrs
                            .get("class")
                            .is_some_and(|s| s.split_whitespace().any(|c| c == "tagul"))
                }
                _ => false,
            };
            if found {
                return true;
            }
        }
        parent = dom.nodes[node].parent;
    }
    false
}

fn unique_tags(values: impl IntoIterator<Item = String>, keywords: bool) -> Vec<String> {
    let mut seen = BTreeSet::new();
    values
        .into_iter()
        .map(|value| trim(&value).to_owned())
        .filter(|value| {
            let key = if keywords {
                casefold(value)
                    .chars()
                    .filter(|c| {
                        !py_space(*c)
                            && !"《》「」『』【】[]()（）<>〈〉·•,.;:!?\"'“”‘’-—_~|/\\".contains(*c)
                            && *c != '\x60'
                    })
                    .collect::<String>()
            } else {
                casefold(value)
            };
            !key.is_empty() && seen.insert(key)
        })
        .collect()
}

fn tags(dom: &Fragment, shuba: bool) -> Vec<String> {
    let selectors: &[&str] = if shuba {
        &["#tagul"]
    } else {
        &["#tagul", "ul.tagul", ".tagul", "#infotag"]
    };
    for selector in selectors {
        let values = unique_tags(
            dom.order(dom.root())
                .into_iter()
                .filter(|&id| {
                    matches!(&dom.nodes[id].kind, Kind::Tag(tag, _, _) if tag == "a")
                        && tag_parent(dom, id, selector)
                })
                .map(|id| dom.text(id, " ")),
            false,
        );
        if !values.is_empty() {
            return values;
        }
    }
    unique_tags(
        property(dom, "name", "keywords")
            .unwrap_or_default()
            .split([',', '，', ';', '；', '|'])
            .map(str::to_owned),
        true,
    )
}

fn shuba_card(html: &str) -> bool {
    let lower = html.to_lowercase();
    lower.contains("class=\"booknav2\"")
        && lower.contains("<h1")
        && lower.contains("/book/")
        && (lower.contains("class=\"addbtn\"")
            || lower.contains("开始阅读")
            || lower.contains("加入书架"))
}

fn unavailable_status(layout: &str, html: &str) -> Option<&'static str> {
    if trim(html).is_empty() {
        return Some("empty");
    }
    let lower = html.to_lowercase();
    if [
        "access verification required",
        "just a moment",
        "verify you are human",
        "checking your browser",
    ]
    .iter()
    .any(|marker| lower.contains(marker))
    {
        return Some("verification");
    }
    if layout == "69shuba" && !shuba_card(html) {
        return Some(if html.contains("推荐小说") {
            "missing"
        } else {
            "catalog_only"
        });
    }
    if layout != "69shuba"
        && ["對不起，依照其他人", "对不起，依照其他人"]
            .iter()
            .any(|marker| html.contains(marker))
    {
        return Some("missing");
    }
    None
}

/// Restricted book-root metadata candidate; no URL fetching or catalogue writes.
pub fn parse_metadata(layout: &str, html: &str) -> BookMetadata {
    if !matches!(
        layout,
        "69shuba"
            | "101kanshu"
            | "101kks"
            | "twkan"
            | "twbook"
            | "greatlyname"
            | "qidiy"
            | "ixdzs8"
            | "ixdzs"
            | "timotxt"
            | "quanben"
            | "nana"
            | "ttks"
            | "xqishuta"
    ) {
        return BookMetadata::unavailable("unsupported");
    }
    if let Some(status) = unavailable_status(layout, html) {
        return BookMetadata::unavailable(status);
    }
    let dom = Fragment::new(html);
    let title = title(&dom);
    if title.is_empty() {
        return BookMetadata::unavailable("unknown");
    }
    if layout == "69shuba" && ["章节列表", "目录", "最新章节", "完整目录"].contains(&title.as_str())
    {
        return BookMetadata::unavailable("catalog_only");
    }
    BookMetadata {
        title,
        chapter_count: chapter_count(&dom),
        tags: tags(&dom, layout == "69shuba"),
        status: "ok",
    }
}
