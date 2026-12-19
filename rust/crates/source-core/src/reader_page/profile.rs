//! Fixed selector policy taken from the frozen built-in profiles.
use crate::html_dom::{Fragment, Kind};
use crate::text_whitespace::trim;
use std::collections::BTreeMap;

// Selector syntax is deliberately limited to the fixed tag/id/class subset
// needed here, not a general CSS parser.
pub(super) struct Rules {
    pub domain: &'static str,
    pub short_warning: usize,
    shuba: bool,
}

pub(super) fn get(layout: &str) -> Option<Rules> {
    let (domain, short_warning, shuba) = match layout {
        "69shuba" => ("69shuba.com", 200, true),
        "101kanshu" => ("101kanshu.com", 200, false),
        "101kks" => ("101kks.com", 600, false),
        "twkan" => ("twkan.com", 200, false),
        "twbook" => ("twbook.cc", 600, false),
        "greatlyname" => ("greatlyname.com", 200, false),
        "qidiy" => ("qidiy.com", 0, false),
        "ixdzs8" => ("ixdzs8.com", 200, false),
        "ixdzs" => ("ixdzs.tw", 200, false),
        "timotxt" => ("timotxt.com", 0, false),
        "quanben" => ("quanben-xiaoshuo.com", 80, false),
        _ => return None,
    };
    Some(Rules {
        domain,
        short_warning,
        shuba,
    })
}

fn attr<'a>(attrs: &'a BTreeMap<String, String>, key: &str) -> &'a str {
    attrs.get(key).map(String::as_str).unwrap_or("")
}

fn matches(kind: &Kind, selector: &str) -> bool {
    let Kind::Tag(tag, attrs, _) = kind else {
        return false;
    };
    if let Some(id) = selector.strip_prefix('#') {
        return attr(attrs, "id") == id;
    }
    let (name, class) = selector.split_once('.').unwrap_or((selector, ""));
    (name.is_empty() || tag == name)
        && (class.is_empty() || attr(attrs, "class").split_whitespace().any(|c| c == class))
}

fn common_noise(kind: &Kind) -> bool {
    [
        "script",
        "style",
        "noscript",
        "template",
        ".ads",
        ".ad",
        ".advert",
        ".advertisement",
        "#ad",
        "#ads",
        ".banner",
        "ins.adsbygoogle",
        ".adsbygoogle",
    ]
    .iter()
    .any(|selector| matches(kind, selector))
}

fn site_noise(kind: &Kind, rules: &Rules) -> bool {
    let Kind::Tag(_, attrs, _) = kind else {
        return false;
    };
    let classes = attr(attrs, "class");
    if rules.shuba || rules.domain == "ixdzs.tw" {
        return ["ads", "google_ads", "ad_"]
            .iter()
            .any(|s| attr(attrs, "id").contains(s) || classes.contains(s));
    }
    let has = |name| classes.split_whitespace().any(|class| class == name);
    (has("hide720") && has("txtinfo")) || has("chase-book-btn")
}

pub(super) fn remove_noise(dom: &mut Fragment, rules: &Rules) {
    for node in &mut dom.nodes {
        let reader_chrome = rules.domain == "greatlyname.com"
            && ["header", "footer", "nav", "ins"]
                .iter()
                .any(|selector| matches(&node.kind, selector));
        let quanben_ad =
            rules.domain == "quanben-xiaoshuo.com" && matches(&node.kind, "ins");
        if common_noise(&node.kind) || site_noise(&node.kind, rules) || reader_chrome || quanben_ad {
            node.removed = true;
        }
    }
}

pub(super) fn title(dom: &Fragment, rules: &Rules) -> String {
    let selectors: &[&str] = if rules.shuba || rules.domain == "ixdzs.tw" {
        &["h1.hide720", "h1", ".chapter-title", ".title"]
    } else if rules.domain == "qidiy.com" {
        &["h1.title"]
    } else {
        &["h1"]
    };
    for selector in selectors {
        if let Some(node) = dom
            .order(dom.root())
            .into_iter()
            .find(|&id| matches(&dom.nodes[id].kind, selector))
        {
            let text = dom.text(node, " ");
            if !trim(&text).is_empty() {
                return text;
            }
        }
    }
    String::new()
}

pub(super) fn container(dom: &Fragment, rules: &Rules) -> Result<usize, bool> {
    let selectors: &[&str] = if rules.shuba {
        &[
            ".txtnav",
            "#txtcontent",
            ".content",
            ".page-content",
            ".con",
        ]
    } else if rules.domain == "twkan.com" {
        &["#txtcontent0", "#txtcontent", ".txtnav"]
    } else if rules.domain == "twbook.cc" {
        &[".content"]
    } else if rules.domain == "greatlyname.com" {
        &[
            "#content",
            "#chaptercontent",
            "#chapter-content",
            ".chapter-content",
            ".read-content",
            ".readcontent",
            ".article-content",
            ".articlebody",
            ".content",
            "article",
        ]
    } else if rules.domain == "qidiy.com" {
        &["#content"]
    } else if rules.domain == "ixdzs8.com" {
        &["section", ".page-content"]
    } else if rules.domain == "ixdzs.tw" {
        &[".page-content", "section"]
    } else if rules.domain == "timotxt.com" {
        &[".chapter-content"]
    } else if rules.domain == "quanben-xiaoshuo.com" {
        &["#articlebody", ".articlebody", "#content", ".content"]
    } else {
        &["#txtcontent"]
    };
    let order = dom.order(dom.root());
    for selector in selectors {
        let mut found = order
            .iter()
            .copied()
            .filter(|&id| matches(&dom.nodes[id].kind, selector));
        if let Some(node) = found.next() {
            if found.next().is_some() {
                return Err(true);
            }
            return Ok(node);
        }
    }
    Err(false)
}

pub(super) fn unavailable_body(raw: &str, rules: &Rules) -> bool {
    rules.domain == "twbook.cc"
        && [
            "努力更新中",
            "報錯後系統會",
            "报错后系统会",
            "小編更新越快",
            "小编更新越快",
            "請您先收藏此頁",
            "请您先收藏此页",
        ]
        .iter()
        .any(|marker| raw.contains(marker))
}
