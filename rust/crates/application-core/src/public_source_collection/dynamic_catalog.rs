//! Explicit anonymous Chrome transport for dynamic catalogue expansion only.
//! Never fall back after an HTTP refusal, reuse account profiles or solve challenges.
use super::identity::Book;
use crate::browser_runtime::{BrowserConfig, BrowserSession, WebDriver};
use fuul_source_core::reader_page::{dynamic_catalog_bound, parse_dynamic_toc, TocEntry};
use ring::rand::{SecureRandom, SystemRandom};
use serde_json::Value;
use std::{
    fs,
    path::PathBuf,
    thread,
    time::{Duration, Instant},
};

type Result<T> = std::result::Result<T, String>;

const DOM: &str = r#"
const visible = e => !!e && !!e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
const blocked = /checking your browser|just a moment|access denied|verify you are human|too many requests/i.test(document.title)
  || Array.from(document.querySelectorAll('#challenge-form,#cf-challenge-running,iframe[src*="captcha"],form[action*="captcha"]')).some(visible);
const labels = new Set(['查看完整章节目录','查看完整章節目錄']);
const candidates = Array.from(document.querySelectorAll('h2.catalog,#loadmore,a.more-btn,button,a'))
  .filter(e => visible(e) && !e.disabled && e.getAttribute('aria-disabled') !== 'true')
  .filter(e => labels.has((e.innerText || '').trim()) ||
     (e.matches('h2.catalog,#loadmore,a.more-btn') &&
       /完整章[节節]|加载更多|載入更多|加载|載入/i.test(e.innerText || '')));
const controls = candidates.filter(e => !candidates.some(other => other!==e && e.contains(other)));
const html = document.documentElement?.outerHTML || '';
return {url:location.href,ready:document.readyState==='complete',blocked,
  html:html.length<=8000000?html:null,controls:controls.length,
  toggle:controls.length===1?controls[0]:null};
"#;

struct Snapshot {
    html: String,
    toggle: Value,
}

fn snapshot(page: &WebDriver, url: &str) -> Result<Option<Snapshot>> {
    let value = page.script(DOM, vec![])?;
    if value["url"].as_str() != Some(url) || page.window_count()? != 1 {
        return Err("dynamic source navigated outside the selected book".into());
    }
    if value["blocked"] != false {
        return Err("dynamic source access refused".into());
    }
    if value["ready"] != true {
        return Ok(None);
    }
    let html = value["html"].as_str().ok_or("oversized dynamic catalog")?;
    if value["controls"].as_u64().is_none_or(|n| n > 1) {
        return Err("ambiguous full-catalog control".into());
    }
    Ok(Some(Snapshot {
        html: html.to_owned(),
        toggle: value["toggle"].clone(),
    }))
}

fn initial(page: &WebDriver, url: &str) -> Result<Snapshot> {
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(20) {
        if let Some(value) = snapshot(page, url)? {
            return Ok(value);
        }
        thread::sleep(Duration::from_millis(500));
    }
    Err("dynamic catalogue not ready".into())
}

fn bound(book: &Book, html: &str) -> Result<(usize, usize)> {
    dynamic_catalog_bound(book.layout(), book.id(), html)
        .map_err(|error| format!("dynamic catalogue refused: {error:?}"))
}

fn complete(book: &Book, html: &str, expected: usize) -> Option<Vec<TocEntry>> {
    parse_dynamic_toc(book.layout(), book.id(), html, expected).ok()
}

fn stable_catalog(
    page: &WebDriver,
    book: &Book,
    url: &str,
    mut expected: usize,
    mut declared: usize,
) -> Result<Vec<TocEntry>> {
    let start = Instant::now();
    let mut previous = None;
    let mut since = Instant::now();
    while start.elapsed() < Duration::from_secs(30) {
        if let Some(value) = snapshot(page, url)? {
            let (highest, count) = bound(book, &value.html)?;
            declared = declared.max(count);
            expected = expected.max(highest).max(declared);
            let rows = if value.toggle.is_null() || declared > 0 {
                complete(book, &value.html, expected)
            } else {
                None
            };
            if rows.is_some() && rows == previous {
                if since.elapsed() >= Duration::from_secs(2) {
                    return rows.ok_or("dynamic catalogue disappeared".into());
                }
            } else {
                previous = rows;
                since = Instant::now();
            }
        } else {
            previous = None;
            since = Instant::now();
        }
        thread::sleep(Duration::from_millis(500));
    }
    Err("full dynamic catalogue was not confirmed".into())
}

fn read(page: &WebDriver, book: &Book) -> Result<Vec<TocEntry>> {
    let url = book.toc_url();
    page.navigate(&url, 25_000)?;
    let first = initial(page, &url)?;
    let (highest, declared) = bound(book, &first.html)?;
    let expected = highest.max(declared);
    if expected == 0 || (first.toggle.is_null() && declared == 0) {
        return Err("no independent dynamic catalogue bound or full-catalog control".into());
    }
    if !first.toggle.is_null() {
        // Exactly one ordinary UI click. Do not retry an uncertain click.
        page.click(&first.toggle)?;
    }
    stable_catalog(page, book, &url, expected, declared)
}

pub(super) fn fresh_directory() -> Result<PathBuf> {
    let mut nonce = [0u8; 16];
    SystemRandom::new()
        .fill(&mut nonce)
        .map_err(|_| "public browser nonce unavailable")?;
    let name = nonce.iter().map(|b| format!("{b:02x}")).collect::<String>();
    let path = std::env::temp_dir().join(format!("fuul-public-reader-{name}"));
    fs::create_dir(&path).map_err(|_| "cannot exclusively create public browser directory")?;
    path.canonicalize()
        .map_err(|_| "public browser directory unavailable".into())
}

pub(super) fn capture(book: &Book, driver: PathBuf) -> Result<Vec<TocEntry>> {
    if !book.is_dynamic() {
        return Err("explicit dynamic catalogue required".into());
    }
    let directory = fresh_directory()?;
    let mut browser = BrowserSession::launch(BrowserConfig {
        driver,
        chrome: None,
        profiles_root: directory.clone(),
        account: 1,
        login: String::new(),
        headless: false,
    })?;
    let result = read(browser.page()?, book);
    // Only the newly allocated anonymous directory is removed, after shutdown.
    browser.close()?;
    fs::remove_dir_all(&directory).map_err(|_| "public browser cleanup failed")?;
    result
}

/// WebDriver owns a blocking HTTP client and must run outside Tokio's context.
/// spawn_blocking inherits that context, so use an explicitly owned OS thread.
pub(super) async fn capture_async(book: Book, driver: PathBuf) -> Result<Vec<TocEntry>> {
    let (send, receive) = tokio::sync::oneshot::channel();
    let worker = thread::Builder::new()
        .name("fuul-public-catalog".into())
        .spawn(move || {
            let _ = send.send(capture(&book, driver));
        })
        .map_err(|_| "cannot start dynamic catalogue worker")?;
    let result = receive.await;
    worker
        .join()
        .map_err(|_| "dynamic catalogue worker panicked")?;
    result.map_err(|_| "dynamic catalogue worker exited without a result".to_owned())?
}
