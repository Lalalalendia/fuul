//! Single public physical-page capture. No login, retry, or challenge handling.
//! The caller independently validates the URL and assembles the chapter.
use super::Result;
use playwright_rs::{GotoOptions, Page, Playwright, WaitUntil};
use playwright_rs::protocol::BrowserContextOptions;
use serde_json::{json, Value};
use std::io::{self, Write};
use std::time::Duration;
use tempfile::tempdir;
use tokio::time::timeout;

fn digits(value: &str) -> bool {
    !value.is_empty() && value.len() <= 20 && value.bytes().all(|b| b.is_ascii_digit())
}

fn target(url: &str) -> Result<(&str, &str)> {
    let (layout, path) = [
        ("69shuba", "https://www.69shuba.com"),
        ("101kanshu", "https://101kanshu.com"),
        ("101kks", "https://101kks.com"),
    ].into_iter().find_map(|(site, host)| {
        url.strip_prefix(host).and_then(|path| path.starts_with("/txt/").then_some((site, path)))
    }).ok_or("invalid public reader origin")?;
    let (book, file) = path.strip_prefix("/txt/").ok_or("invalid chapter path")?
        .split_once('/').ok_or("invalid chapter path")?;
    let (stem, extension) = file.rsplit_once('.').ok_or("invalid chapter file")?;
    let id = if layout == "69shuba" {stem.strip_suffix("_2").unwrap_or(stem)} else {stem};
    if !digits(book) || !digits(id) || !matches!(extension, "htm" | "html") {
        return Err("invalid public chapter identity".into());
    }
    Ok((layout, path))
}

fn receipt(url: &str, status: u64, outcome: &str, html: Option<String>) -> Value {
    json!({"protocol":1,"closed":true,"url":url,"status":status,"outcome":outcome,"html":html})
}

fn verification(title: &str, html: &str) -> bool {
    let title = title.to_lowercase();
    let html = html.to_lowercase();
    ["access verification required", "just a moment", "verify you are human", "attention required",
     "checking your browser", "安全验证", "安全驗證"].iter().any(|marker| title.contains(marker))
        || ["cf-browser-verification", "cf-challenge", "cf-turnstile", "/cdn-cgi/challenge-platform",
            "對不起，依照其他人", "对不起，依照其他人"].iter().any(|marker| html.contains(marker))
}

async fn inspect(page: &Page, destination: &str, logical: &str, layout: &str) -> Result<Value> {
    let response = page.goto(destination, Some(GotoOptions::new()
        .wait_until(WaitUntil::DomContentLoaded).timeout(Duration::from_secs(25))))
        .await?.ok_or("missing reader response")?;
    let status = response.status() as u64;
    if status != 200 {
        return Ok(receipt(logical, status, "denied", None));
    }
    if page.url() != destination {
        return Ok(receipt(logical, status, "wrong_page", None));
    }
    let title = page.title().await?;
    let html = page.content().await?;
    if verification(&title, &html) {
        return Ok(receipt(logical, status, "verification", None));
    }
    let selectors: &[&str] = if layout == "69shuba" {
        &[".txtnav", "#txtcontent", ".content", ".page-content", ".con"]
    } else { &["#txtcontent"] };
    for selector in selectors {
        let locator = page.locator(*selector);
        let count = locator.count().await?;
        if count == 0 { continue; }
        if count != 1 { return Ok(receipt(logical, status, "ambiguous", None)); }
        if !locator.is_visible().await? { return Ok(receipt(logical, status, "empty", None)); }
        // Capture again only on the confirmed page. Any verification evidence
        // is a refusal, even if a content-like element is present.
        let html = page.content().await?;
        if page.url() != destination {
            return Ok(receipt(logical, status, "wrong_page", None));
        }
        if verification(&page.title().await?, &html) {
            return Ok(receipt(logical, status, "verification", None));
        }
        return Ok(receipt(logical, status, "ready", Some(html)));
    }
    Ok(receipt(logical, status, "empty", None))
}

pub(super) async fn run(url: &str, fixture: Option<&str>) -> Result<()> {
    let (layout, path) = target(url)?;
    let destination = if let Some(origin) = fixture {
        super::worker::validate_origin(origin)?;
        format!("{origin}/pilot/{layout}{path}")
    } else {
        url.to_owned()
    };
    let pw = Playwright::launch().await?;
    let profile = tempdir()?;
    let options = BrowserContextOptions::builder()
        .channel("chrome".to_owned()).headless(fixture.is_some()).chromium_sandbox(true).build();
    let context = pw.chromium().launch_persistent_context_with_options(
        profile.path().to_str().ok_or("non-UTF-8 reader profile")?, options,
    ).await?;
    let result = async {
        let page = context.new_page().await?;
        timeout(Duration::from_secs(35), inspect(&page, &destination, url, layout)).await?
    }.await;
    timeout(Duration::from_secs(15), context.close()).await??;
    // No snapshot leaves the subprocess until context.close is confirmed.
    let bytes = serde_json::to_vec(&result?)?;
    if bytes.len() as u64 >= super::worker::MAX_LINE {
        return Err("reader snapshot exceeds bounded protocol".into());
    }
    let mut output = io::stdout().lock();
    output.write_all(&bytes)?;
    output.write_all(b"\n")?;
    output.flush()?;
    Ok(())
}
