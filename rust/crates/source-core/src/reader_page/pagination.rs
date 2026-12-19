//! Plan only a confirmed same-chapter continuation from an available snapshot.
//! No fetching, profile use, or external access.
use crate::html_dom::{Fragment, Kind};
use crate::text_whitespace::trim;

pub type PageSnapshot<'a> = (&'a str, u16, &'a str);

const HOST: &str = "https://www.69shuba.com";

fn shuba_path(url: &str) -> Option<(&str, &str, &str)> {
    let path = url.strip_prefix(HOST)?.strip_prefix("/txt/")?;
    let (book, file) = path.split_once('/')?;
    let (stem, extension) = file.rsplit_once('.')?;
    if book.is_empty()
        || !book.bytes().all(|b| b.is_ascii_digit())
        || !matches!(extension, "htm" | "html")
    {
        return None;
    }
    let id = stem.strip_suffix("_2").unwrap_or(stem);
    if id.is_empty() || !id.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    Some((book, stem, extension))
}

pub fn page_limit(layout: &str) -> usize {
    match layout {
        "69shuba" => 2,
        "greatlyname" => 10,
        "qidiy" | "nana" | "xqishuta" => 20,
        _ => 1,
    }
}

fn serial_route(layout: &str) -> Option<(&'static str, &'static str)> {
    match layout {
        "greatlyname" => Some(("https://www.greatlyname.com", "/shu/")),
        "qidiy" => Some(("https://www.qidiy.com", "/book/")),
        "nana" => Some(("https://www.nana00.com", "/")),
        _ => None,
    }
}

fn digits(value: &str) -> bool {
    !value.is_empty() && value.len() <= 20 && value.bytes().all(|b| b.is_ascii_digit())
}

fn serial_path<'a>(layout: &str, url: &'a str) -> Option<(&'a str, &'a str, usize)> {
    let (host, prefix) = serial_route(layout)?;
    let path = url.strip_prefix(host)?.strip_prefix(prefix)?;
    let (book, file) = path.split_once('/')?;
    let stem = file.strip_suffix(".html")?;
    let separator = if layout == "qidiy" { '/' } else { '_' };
    let (chapter, page) = match stem.split_once(separator) {
        Some((chapter, page)) => (chapter, page.parse::<usize>().ok()?),
        None => (stem, 1),
    };
    let book_valid = if layout == "nana" {
        book.strip_prefix("xs").is_some_and(digits)
    } else {
        digits(book)
    };
    if !book_valid || !digits(chapter) || page == 0 || page > page_limit(layout) {
        return None;
    }
    Some((book, chapter, page))
}

fn expected_serial(layout: &str, url: &str) -> Result<String, &'static str> {
    let (book, chapter, page) = serial_path(layout, url).ok_or("unsupported_chapter_url")?;
    let (host, prefix) = serial_route(layout).ok_or("unsupported_layout")?;
    let sep = if layout == "qidiy" { '/' } else { '_' };
    Ok(format!(
        "{host}{prefix}{book}/{chapter}{sep}{}.html",
        page + 1
    ))
}

fn serial_target(layout: &str, href: &str, current: &str) -> Option<String> {
    let (host, _) = serial_route(layout)?;
    let alternate = host.replace("://www.", "://");
    if href.starts_with('/') && !href.starts_with("//") {
        return Some(format!("{host}{href}"));
    }
    if let Some(path) = href.strip_prefix(&alternate) {
        return Some(format!("{host}{path}"));
    }
    if href.starts_with(host) {
        return Some(href.to_owned());
    }
    if href
        .bytes()
        .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'.' | b'/'))
        && !href.contains("..")
    {
        let directory = current.rsplit_once('/')?.0;
        return Some(format!("{directory}/{href}"));
    }
    None
}

fn forward_label(label: &str) -> bool {
    let compact = label.split_whitespace().collect::<String>();
    ["下一页", "下一頁", "下页", "下頁"].contains(&compact.as_str())
        || (compact.starts_with("本章未完")
            && (compact.contains("下一页") || compact.contains("下一頁")))
}

fn nana_counter(dom: &Fragment, url: &str, next: bool) -> Result<(), &'static str> {
    let Some(heading) = dom.first(dom.root(), &["h1"]) else {
        return Err("unconfirmed_page");
    };
    let title = dom.text(heading, " ");
    let pattern = regex::Regex::new(r"[（(]\s*(\d+)\s*/\s*(\d+)\s*[）)]\s*$").unwrap();
    let Some(captures) = pattern.captures(&title) else {
        return Ok(());
    };
    let page = captures[1]
        .parse::<usize>()
        .map_err(|_| "unconfirmed_page")?;
    let total = captures[2]
        .parse::<usize>()
        .map_err(|_| "unconfirmed_page")?;
    if serial_path("nana", url).map(|row| row.2) != Some(page)
        || total < page
        || total > page_limit("nana")
        || next != (page < total)
    {
        return Err("unconfirmed_continuation");
    }
    Ok(())
}

fn serial_continuation(
    layout: &str,
    url: &str,
    html: &str,
) -> Result<Option<String>, &'static str> {
    let expected = expected_serial(layout, url)?;
    let dom = Fragment::new(html);
    let mut found = None;
    for node in dom.order(dom.root()) {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[node].kind else {
            continue;
        };
        if tag != "a" || !forward_label(&dom.text(node, " ")) {
            continue;
        }
        let href = attrs
            .get("href")
            .map(|s| trim(s))
            .ok_or("missing_continuation")?;
        if serial_target(layout, href, url).as_deref() != Some(expected.as_str())
            || serial_path(layout, &expected).is_none()
        {
            return Err("unconfirmed_continuation");
        }
        found = Some(expected.clone());
    }
    if found.is_none()
        && [
            "本章未完，请点击下一页继续阅读",
            "本章未完，請點擊下一頁繼續閱讀",
        ]
        .iter()
        .any(|marker| dom.text(dom.root(), " ").contains(marker))
    {
        return Err("missing_continuation");
    }
    if layout == "nana" {
        nana_counter(&dom, url, found.is_some())?;
    }
    Ok(found)
}

fn single_page_continuation(html: &str) -> Result<Option<String>, &'static str> {
    let dom = Fragment::new(html);
    for id in dom.order(dom.root()) {
        let Kind::Tag(tag, _, _) = &dom.nodes[id].kind else {
            continue;
        };
        if tag == "a" && ["下一页", "下一頁", "下页", "下頁"].contains(&dom.text(id, " ").as_str())
        {
            // The old profiles do not establish an exact physical-page route.
            // Never guess or concatenate the following logical chapter.
            return Err("unconfirmed_single_page_continuation");
        }
    }
    let body = dom.text(dom.root(), " ");
    if [
        "本章未完，请点击下一页继续阅读",
        "本章未完，請點擊下一頁繼續閱讀",
    ]
    .iter()
    .any(|marker| body.contains(marker))
    {
        return Err("unconfirmed_single_page_continuation");
    }
    Ok(None)
}

pub fn continuation(layout: &str, url: &str, html: &str) -> Result<Option<String>, &'static str> {
    if layout == "xqishuta" {
        return super::toc::xq_continuation(url, html);
    }
    if matches!(layout, "ixdzs" | "ixdzs8" | "timotxt" | "quanben" | "ttks") {
        return single_page_continuation(html);
    }
    if serial_route(layout).is_some() {
        return serial_continuation(layout, url, html);
    }
    // These frozen profiles own a one-physical-page contract.
    if matches!(layout, "101kanshu" | "101kks" | "twkan" | "twbook") {
        return Ok(None);
    }
    if layout != "69shuba" {
        return Err("unsupported_layout");
    }
    let (book, stem, extension) = shuba_path(url).ok_or("unsupported_chapter_url")?;
    let (id, second) = stem
        .strip_suffix("_2")
        .map_or((stem, false), |id| (id, true));
    let expected = format!("{HOST}/txt/{book}/{id}_2.{extension}");
    let dom = Fragment::new(html);
    let mut found = None;
    for node in dom.order(dom.root()) {
        let Kind::Tag(tag, attrs, _) = &dom.nodes[node].kind else {
            continue;
        };
        let label = dom.text(node, " ").to_lowercase();
        let link_next = tag == "link"
            && attrs
                .get("rel")
                .is_some_and(|s| s.split_whitespace().any(|word| word == "next"));
        let anchor_next = tag == "a"
            && (attrs.get("id").is_some_and(|s| s == "next")
                || attrs
                    .get("class")
                    .is_some_and(|s| s.split_whitespace().any(|word| word == "next")));
        if !link_next && !anchor_next {
            continue;
        }
        // A logical next-chapter action is not a physical continuation.
        if ["下一章", "下一節", "下一节", "next chapter"]
            .iter()
            .any(|marker| label.contains(marker))
        {
            continue;
        }
        let href = attrs.get("href").map(|s| trim(s)).unwrap_or("");
        if href.is_empty() || href == "#" {
            continue;
        }
        let target = if href.starts_with('/') && !href.starts_with("//") {
            format!("{HOST}{href}")
        } else {
            href.to_owned()
        };
        if target != expected || second {
            return Err("unconfirmed_continuation");
        }
        found = Some(target);
    }
    Ok(found)
}

fn confirm_next(expected: Option<&str>, actual: Option<&str>) -> Result<(), &'static str> {
    match (expected, actual) {
        (None, None) => Ok(()),
        (None, Some(_)) => Err("unexpected_page"),
        (Some(_), None) => Err("missing_or_extra_page"),
        (Some(expected), Some(actual)) if expected != actual => Err("unconfirmed_page"),
        _ => Ok(()),
    }
}

pub(super) fn validate(
    layout: &str,
    first_url: &str,
    pages: &[PageSnapshot<'_>],
) -> Result<(), &'static str> {
    let Some(&(url, status, _)) = pages.first() else {
        return Err("missing_page");
    };
    if url != first_url || status != 200 {
        return Err("unconfirmed_page");
    }
    if layout == "69shuba" {
        let (_, stem, _) = shuba_path(url).ok_or("unsupported_chapter_url")?;
        if stem.ends_with("_2") {
            return Err("missing_first_page");
        }
    }
    if serial_route(layout).is_some() {
        if serial_path(layout, url).map(|p| p.2) != Some(1) {
            return Err("missing_first_page");
        }
    }
    if layout == "xqishuta" && !super::toc::xq_first_physical(url) {
        return Err("missing_first_page");
    }
    if pages.len() > page_limit(layout) && page_limit(layout) > 1 {
        return Err(if layout == "69shuba" {
            "missing_or_extra_page"
        } else {
            "too_many_pages"
        });
    }
    for (index, &(url, status, html)) in pages.iter().enumerate() {
        if status != 200 {
            return Err("unconfirmed_page");
        }
        let actual = pages.get(index + 1).map(|p| p.0);
        let expected = continuation(layout, url, html)?;
        confirm_next(expected.as_deref(), actual)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{continuation, validate};

    #[test]
    fn nana_requires_all_physical_pages_of_the_same_chapter() {
        let first = "https://www.nana00.com/xs42/7.html";
        let second = "https://www.nana00.com/xs42/7_2.html";
        let one = "<h1>第一章（1/2）</h1><a href='7_2.html'>下一頁</a>";
        let two = "<h1>第一章（2/2）</h1><a href='8.html'>下一章</a>";
        assert!(validate("nana", first, &[(first, 200, one), (second, 200, two)]).is_ok());
        assert!(validate("nana", first, &[(first, 200, one)]).is_err());
        assert!(continuation("nana", first, "<h1>第一章（1/2）</h1>").is_err());
        assert!(continuation(
            "nana",
            first,
            "<h1>第一章</h1><a href='/xs43/7_2.html'>下一頁</a>"
        )
        .is_err());
        assert!(continuation(
            "nana",
            first,
            "<h1>第一章</h1><a href='7_3.html'>下一頁</a>"
        )
        .is_err());
    }

    #[test]
    fn legacy_page_rejections_keep_their_public_error_codes() {
        let first = "https://www.69shuba.com/txt/123/9.html";
        let second = "https://www.69shuba.com/txt/123/9_2.html";
        let other = "https://www.69shuba.com/txt/123/10.html";
        let link = "<a id='next' href='/txt/123/9_2.html'>下一页</a>";
        assert_eq!(
            validate("69shuba", first, &[(first, 200, link), (other, 200, "")]),
            Err("unconfirmed_page")
        );
        assert_eq!(
            validate("69shuba", first, &[(first, 200, link), (second, 403, "")]),
            Err("unconfirmed_page")
        );
        assert_eq!(
            validate("69shuba", first, &[(first, 200, link)]),
            Err("missing_or_extra_page")
        );
        let single = "https://101kks.com/txt/123/9.html";
        assert_eq!(
            validate("101kks", single, &[(single, 200, ""), (second, 200, "")]),
            Err("unexpected_page")
        );
    }

    #[test]
    fn ixdzs_logical_next_chapter_is_never_a_continuation() {
        for layout in ["ixdzs", "ixdzs8"] {
            assert_eq!(
                continuation(layout, "", "<a href='p2.html'>下一章</a>"),
                Ok(None)
            );
            assert!(continuation(layout, "", "<a href='p1_2.html'>下一頁</a>").is_err());
        }
    }

    #[test]
    fn serial_chapter_never_crosses_book_or_chapter_and_requires_all_pages() {
        for (layout, first, second, third) in [
            (
                "greatlyname",
                "https://www.greatlyname.com/shu/1/9.html",
                "https://www.greatlyname.com/shu/1/9_2.html",
                "https://www.greatlyname.com/shu/1/9_3.html",
            ),
            (
                "qidiy",
                "https://www.qidiy.com/book/1/9.html",
                "https://www.qidiy.com/book/1/9/2.html",
                "https://www.qidiy.com/book/1/9/3.html",
            ),
        ] {
            let one = format!("<a href='{second}'>下一頁</a>");
            let two = format!("<a href='{third}'>下一页</a>");
            let last = "<a href='/elsewhere'>下一章</a>";
            let pages = [
                (first, 200, one.as_str()),
                (second, 200, two.as_str()),
                (third, 200, last),
            ];
            assert!(validate(layout, first, &pages).is_ok());
            assert!(validate(layout, first, &pages[..2]).is_err());
            assert!(validate(layout, second, &pages[1..]).is_err());
            assert!(continuation(
                layout,
                first,
                "<a href='https://evil.test/2.html'>下一頁</a>"
            )
            .is_err());
            assert!(continuation(layout, first, "<p>本章未完，请点击下一页继续阅读</p>").is_err());
        }
    }
}
