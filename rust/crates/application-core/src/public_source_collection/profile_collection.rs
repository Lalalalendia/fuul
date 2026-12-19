//! Bounded HTTP collection for reviewed static legacy profiles.
use super::http;
use fuul_source_core::{
    profile_reader::{self, continuation, parse_body, ProfileBook, ShubaCatalog, SuduguCatalog},
    reader_page::{ReaderPage, TocEntry},
};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

pub(super) async fn catalog(
    client: &mut http::Client,
    book: &ProfileBook,
    first: &str,
) -> Result<Vec<TocEntry>> {
    if book.domain() == "sudugu.org" {
        let mut scan = SuduguCatalog::new(book, first)?;
        while let Some(url) = scan.next_url() {
            let html = client.read(&url).await?;
            scan.observe(&url, &html)?;
        }
        return Ok(scan.finish()?);
    }
    if book.domain() != "shubaowb.com" {
        return Ok(profile_reader::catalog(book, first)?);
    }
    let mut scan = ShubaCatalog::new(book, first)?;
    while let Some(url) = scan.next_url() {
        let html = client.read(&url).await?;
        scan.observe(&url, &html)?;
    }
    Ok(scan.finish()?)
}

pub(super) async fn chapter(
    client: &mut http::Client,
    book: &ProfileBook,
    url: &str,
    title: &str,
) -> Result<ReaderPage> {
    if book.browser_only() {
        return Err("this profile requires visible Chrome".into());
    }
    let mut next = Some(url.to_owned());
    let mut parts = Vec::new();
    let mut size = 0usize;
    let mut page_title = title.to_owned();
    while let Some(current) = next {
        if parts.len() >= book.spec().pages {
            return Err("profile chapter continuation limit".into());
        }
        let html = client.read(&current).await?;
        let page = parse_body(book.spec(), &html, &page_title)?;
        page_title = page.title;
        size = size.saturating_add(page.text.len() + 1);
        if size > 2 * 1024 * 1024 {
            return Err("profile chapter exceeds storage limit".into());
        }
        next = continuation(book, &current, &html)?;
        parts.push(page.text);
    }
    let text = parts.join("\n");
    let count = text.chars().count();
    let warning = if count < book.spec().minimum {
        format!("short chapter accepted: {count} < {}", book.spec().minimum)
    } else {
        String::new()
    };
    Ok(ReaderPage {
        title: page_title,
        text,
        warning,
    })
}
