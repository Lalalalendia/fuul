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

pub fn continuation(layout: &str, url: &str, html: &str) -> Result<Option<String>, &'static str> {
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

pub(super) fn validate(
    layout: &str,
    first_url: &str,
    pages: &[PageSnapshot<'_>],
) -> Result<(), &'static str> {
    let Some(&(url, status, html)) = pages.first() else {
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
    match continuation(layout, url, html)? {
        None if pages.len() == 1 => Ok(()),
        None => Err("unexpected_page"),
        Some(expected) => {
            if pages.len() != 2 {
                return Err("missing_or_extra_page");
            }
            let (next_url, next_status, next_html) = pages[1];
            if next_status != 200 || next_url != expected {
                return Err("unconfirmed_page");
            }
            if continuation(layout, next_url, next_html)?.is_some() {
                return Err("extra_continuation");
            }
            Ok(())
        }
    }
}
