//! Offline reader-page extraction for supported source layouts.
//! No fetching, credentials, browser decisions or database access.
mod ebook;
mod fiction;
mod metadata;
mod pagination;
mod profile;
mod text;
mod toc;
mod xq;

use crate::html_dom::Fragment;
pub use ebook::{EbookCatalog, EbookChapter};
pub use fiction::{fiction_catalog, fiction_chapter, FictionText};
pub use metadata::{parse_metadata, BookMetadata};
pub use pagination::{continuation as next_physical_page, page_limit, PageSnapshot};
pub use text::clean_for_domain;
pub use xq::{xq_logical_chapter, XqCatalog};
pub use toc::{
    assemble_catalog, catalog_urls, dynamic_catalog_bound, parse_dynamic_toc, parse_toc, TocEntry,
    TocError,
};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReaderPage {
    pub title: String,
    pub text: String,
    pub warning: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ReaderError {
    UnknownLayout,
    Missing,
    Ambiguous,
    Empty,
    Verification,
}

impl ReaderError {
    pub fn reason(self) -> &'static str {
        match self {
            Self::UnknownLayout => "unknown_layout",
            Self::Missing | Self::Empty => "empty",
            Self::Ambiguous => "ambiguous",
            Self::Verification => "verification",
        }
    }
}

/// Parse an already available HTML snapshot. This is a conservative candidate:
/// do not treat an unrecognized or duplicate container as successful text.
pub fn parse(layout: &str, html: &str, title_hint: &str) -> Result<ReaderPage, ReaderError> {
    let rules = profile::get(layout).ok_or(ReaderError::UnknownLayout)?;
    let mut dom = Fragment::new(html);
    if let Some(node) = dom.first(dom.root(), &["title"]) {
        let title = dom.text(node, " ").to_lowercase();
        if title.contains("access verification required")
            || title.contains("just a moment")
            || title.contains("verify you are human")
            || title.contains("checking your browser")
        {
            return Err(ReaderError::Verification);
        }
    }
    profile::remove_noise(&mut dom, &rules);
    let page_title = text::page_title(&profile::title(&dom, &rules), rules.domain);
    let hint = text::normalize(title_hint);
    if layout == "xqishuta" && !xq::title_matches(&page_title, &hint) {
        return Err(ReaderError::Missing);
    }
    let title = if hint.is_empty() { &page_title } else { &hint };
    let raw = profile::body(&dom, &rules).map_err(|ambiguous| {
        if ambiguous {
            ReaderError::Ambiguous
        } else {
            ReaderError::Missing
        }
    })?;
    let raw = text::normalize(&raw);
    if profile::unavailable_body(&raw, &rules) {
        return Err(ReaderError::Empty);
    }
    let body = text::finish(&raw, &page_title, title, rules.domain);
    if !profile::valid_body(layout, &body) {
        return Err(ReaderError::Empty);
    }
    let count = body.chars().count();
    let warning = if count < rules.short_warning {
        format!("short chapter accepted: {count} < {}", rules.short_warning)
    } else {
        String::new()
    };
    Ok(ReaderPage {
        title: title.to_owned(),
        text: body,
        warning,
    })
}

/// Assemble only complete, already supplied physical pages. There is no
/// partial-success body when a page is missing, denied, or belongs elsewhere.
pub fn assemble(
    layout: &str,
    url: &str,
    title_hint: &str,
    pages: &[PageSnapshot<'_>],
) -> Result<ReaderPage, &'static str> {
    pagination::validate(layout, url, pages)?;
    let rules = profile::get(layout).ok_or("unknown_layout")?;
    let mut title = String::new();
    let mut parts = Vec::new();
    for &(_, _, html) in pages {
        let page = parse(layout, html, title_hint).map_err(ReaderError::reason)?;
        if title.is_empty() {
            title = page.title;
        }
        parts.push(page.text);
    }
    let text = text::normalize(&parts.join("\n"));
    let count = text.chars().count();
    let warning = if count < rules.short_warning {
        format!("short chapter accepted: {count} < {}", rules.short_warning)
    } else {
        String::new()
    };
    Ok(ReaderPage {
        title,
        text,
        warning,
    })
}

#[cfg(test)]
mod tests {
    #[test]
    fn nana_and_ttks_keep_prose_without_navigation_or_promotional_suffix() {
        let nana = "<h1>第一章（1/2）</h1><div id='content'><p>第一章（1/2）</p><p>正文一。</p><p>正文二。</p><p>下一頁</p><p>熱門推薦</p><p>Bad</p></div>";
        let page = super::parse("nana", nana, "").unwrap();
        assert_eq!(page.title, "第一章");
        assert_eq!(page.text, "正文一。\n正文二。");
        let text = "正文保持原有内容。".repeat(12);
        let html = format!(
            "<h1>序章</h1><div class='content'><p>{text}〖記住本站域名天天看小說 ttks.tw</p></div>"
        );
        assert_eq!(super::parse("ttks", &html, "").unwrap().text, text);
        assert!(super::parse(
            "ttks",
            "<h1>序章</h1><div class='content'><p>Checking your browser.</p></div>",
            ""
        )
        .is_err());
    }

    #[test]
    fn static_directory_readers_do_not_accept_ambiguous_or_partial_bodies() {
        let timo =
            "<h1>第一章</h1><div class='chapter-content'><p>正文一。</p><p>正文二。</p></div>";
        let page = super::parse("timotxt", timo, "").unwrap();
        assert_eq!(page.text, "正文一。\n正文二。");
        let text = "正文保持原有内容。".repeat(12);
        let html = format!(
            "<h1>序章</h1><div id='articlebody'><p>{text}</p><ins>广告</ins><p>下一章 继续</p></div>"
        );
        assert_eq!(super::parse("quanben", &html, "").unwrap().text, text);
        assert!(super::parse("quanben", "<div id='articlebody'>short</div>", "").is_err());
        let next = format!("{html}<a href='2.html'>下一頁</a>");
        assert!(super::next_physical_page("quanben", "", &next).is_err());
        assert_eq!(
            super::next_physical_page("quanben", "", "<a href='2.html'>下一章</a>"),
            Ok(None)
        );
    }

    use super::{parse, ReaderError};

    #[test]
    fn short_prose_is_a_warning_not_a_failure() {
        let page = parse(
            "101kks",
            "<h1>第1章</h1><div id='txtcontent'><p>正文。</p></div>",
            "",
        )
        .unwrap();
        assert_eq!(page.title, "第1章");
        assert_eq!(page.text, "正文。");
        assert_eq!(page.warning, "short chapter accepted: 3 < 600");
    }

    #[test]
    fn restored_layouts_preserve_text_and_reject_repair_shells() {
        let page = parse(
            "twkan",
            "<h1>第1章</h1><div id='txtcontent0'><p>正文。</p><p>網站仍然存在。</p><span class='ad'>AD</span></div>",
            "",
        )
        .unwrap();
        assert_eq!(page.text, "正文。\n網站仍然存在。");
        let page = parse(
            "twbook",
            "<h1>第一章</h1><div class='content'><p>正文。</p><p>溫馨提示：網站即將改版</p><p>Footer</p></div>",
            "",
        )
        .unwrap();
        assert_eq!(page.text, "正文。");
        assert_eq!(
            parse("twbook", "<div class='content'>努力更新中</div>", ""),
            Err(ReaderError::Empty)
        );
        assert_eq!(
            parse(
                "twkan",
                "<div id='txtcontent0'>a</div><div id='txtcontent0'>b</div>",
                ""
            ),
            Err(ReaderError::Ambiguous)
        );
    }

    #[test]
    fn refuse_ambiguous_or_verification_documents() {
        assert_eq!(
            parse(
                "69shuba",
                "<div class='txtnav'>one</div><div class='txtnav'>two</div>",
                ""
            ),
            Err(ReaderError::Ambiguous)
        );
        assert_eq!(
            parse(
                "101kanshu",
                "<title>Just a moment</title><div id='txtcontent'>fake</div>",
                ""
            ),
            Err(ReaderError::Verification)
        );
        assert_eq!(
            parse(
                "69shuba",
                "<div class='txtnav'><p class='ad'>ad</p></div>",
                ""
            ),
            Err(ReaderError::Empty)
        );
    }
}
