//! Explicit public HTTPS reads for supported source layouts.
mod dynamic_catalog;
mod fiction_browser;
mod http;
mod identity;
mod profile_collection;

use fuul_source_core::reader_page::{
    assemble, assemble_catalog, catalog_urls, next_physical_page, page_limit, parse, parse_toc,
    EbookCatalog, EbookChapter, ReaderPage, TocEntry, XqCatalog,
};
pub use identity::Book;
use serde_json::{json, Value};
use std::path::PathBuf;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

pub struct Reader {
    client: http::Client,
    book: Book,
    driver: Option<PathBuf>,
    fiction: Option<fiction_browser::Browser>,
}

impl Reader {
    pub fn new(book: Book) -> Result<Self> {
        Self::with_driver(book, None)
    }

    pub fn with_driver(book: Book, driver: Option<PathBuf>) -> Result<Self> {
        if book.is_dynamic() != driver.is_some() {
            return Err(
                "dynamic source requires explicit ChromeDriver selection; no automatic fallback"
                    .into(),
            );
        }
        if driver
            .as_ref()
            .is_some_and(|path| !path.is_absolute() || !path.is_file())
        {
            return Err("invalid explicit ChromeDriver path".into());
        }
        let fiction = if book.layout() == "fictionzone"
            || book
                .profile_book()
                .is_some_and(|profile| profile.browser_only())
        {
            let driver = driver
                .clone()
                .ok_or("explicit FictionZone ChromeDriver required")?;
            Some(fiction_browser::Browser::new(book.clone(), driver)?)
        } else {
            None
        };
        Ok(Self {
            client: http::Client::new()?,
            book,
            driver,
            fiction,
        })
    }

    async fn catalog(&mut self) -> Result<Vec<TocEntry>> {
        if let Some(browser) = &self.fiction {
            return Ok(browser.catalog().await?);
        }
        if let Some(driver) = self.driver.clone() {
            let book = self.book.clone();
            return dynamic_catalog::capture_async(book, driver)
                .await
                .map_err(Into::into);
        }
        let html = self.client.read(&self.book.toc_url()).await?;
        if let Some(book) = self.book.profile_book() {
            return profile_collection::catalog(&mut self.client, book, &html).await;
        }
        match self.book.layout() {
            "qidiy" => self.qidiy_toc(html).await,
            "ffxs8" => self.ebook_toc(&html).await,
            "xqishuta" => self.xq_toc(html).await,
            _ => parse_toc(self.book.layout(), self.book.id(), &html, 5000)
                .map_err(|error| format!("catalog refused: {error:?}").into()),
        }
    }

    pub async fn toc(&mut self) -> Result<Vec<Value>> {
        let rows = self.catalog().await?;
        Ok(rows
            .into_iter()
            .enumerate()
            .map(|(i, row)| json!({"index":i+1,"title":row.title,"url":row.url}))
            .collect())
    }

    async fn qidiy_toc(&mut self, first: String) -> Result<Vec<TocEntry>> {
        let urls = catalog_urls(self.book.id(), &first)
            .map_err(|error| format!("catalog plan refused: {error:?}"))?;
        if urls.first() != Some(&self.book.toc_url()) {
            return Err("unconfirmed first catalog page".into());
        }
        let mut bytes = first.len();
        let mut bodies = vec![first];
        for url in &urls[1..] {
            let html = self.client.read(url).await?;
            bytes = bytes.saturating_add(html.len());
            if bytes > 64 * 1024 * 1024 {
                return Err("catalog exceeds aggregate size limit".into());
            }
            bodies.push(html);
        }
        let pages = urls
            .iter()
            .zip(&bodies)
            .map(|(url, html)| (url.as_str(), html.as_str()))
            .collect::<Vec<_>>();
        assemble_catalog(self.book.id(), &pages, 5000)
            .map_err(|error| format!("catalog refused: {error:?}").into())
    }

    async fn xq_toc(&mut self, first: String) -> Result<Vec<TocEntry>> {
        let mut catalog = XqCatalog::new(self.book.id())?;
        let url = self.book.toc_url();
        catalog.observe(&url, &first)?;
        while let Some(url) = catalog.next_url() {
            let html = self.client.read(&url).await?;
            catalog.observe(&url, &html)?;
        }
        Ok(catalog.finish()?)
    }

    async fn ebook_toc(&mut self, html: &str) -> Result<Vec<TocEntry>> {
        let mut scan = EbookCatalog::from_book(self.book.id(), html)?;
        let mut pages = 0usize;
        while let Some(url) = scan.next_url() {
            let body = self.client.read(&url).await?;
            scan.observe(&url, &body)?;
            pages += 1;
            if pages % 25 == 0 {
                eprintln!("FFXS8_CATALOG_PROGRESS {pages}");
            }
        }
        Ok(scan.finish()?)
    }

    async fn ebook_chapter(&mut self, url: &str, title: &str) -> Result<ReaderPage> {
        let plan = EbookChapter::parse(self.book.id(), url)?;
        let mut parts = Vec::new();
        let mut size = 0usize;
        for physical in plan.physical_urls() {
            let html = self.client.read(&physical).await?;
            let text = plan.section_text(&physical, &html, title)?;
            size = size.saturating_add(text.len());
            if size > 2 * 1024 * 1024 {
                return Err("logical ebook chapter exceeds size limit".into());
            }
            if !text.is_empty() {
                parts.push(text);
            }
        }
        if parts.is_empty() {
            return Err("empty logical ebook chapter".into());
        }
        let text = parts.join("\n");
        let count = text.chars().count();
        let warning = if count < 80 {
            format!("short chapter accepted: {count} < 80")
        } else {
            String::new()
        };
        Ok(ReaderPage {
            title: title.to_owned(),
            text,
            warning,
        })
    }

    pub async fn chapter(&mut self, entry: &Value) -> Result<ReaderPage> {
        let url = entry["url"].as_str().ok_or("missing chapter URL")?;
        let title = entry["title"].as_str().ok_or("missing chapter title")?;
        self.book.check_chapter(url)?;
        if let Some(browser) = &self.fiction {
            let page = browser.chapter(url, title).await?;
            let count = page.text.chars().count();
            let warning = if count < 200 {
                format!("short chapter accepted: {count} < 200")
            } else {
                String::new()
            };
            return Ok(ReaderPage {
                title: page.title,
                text: page.text,
                warning,
            });
        }
        if let Some(book) = self.book.profile_book() {
            return profile_collection::chapter(&mut self.client, book, url, title).await;
        }
        let layout = self.book.layout();
        if layout == "ffxs8" {
            return self.ebook_chapter(url, title).await;
        }
        let mut owned = Vec::new();
        let mut next = Some(url.to_owned());
        let mut bytes = 0usize;
        while let Some(current) = next {
            if owned.len() >= page_limit(layout) {
                return Err("chapter continuation limit exceeded".into());
            }
            let html = self.client.read(&current).await?;
            bytes = bytes.saturating_add(html.len());
            if bytes > 32 * 1024 * 1024 {
                return Err("chapter exceeds aggregate size limit".into());
            }
            parse(layout, &html, title).map_err(|error| error.reason())?;
            next = next_physical_page(layout, &current, &html)?;
            owned.push((current, html));
        }
        let pages = owned
            .iter()
            .map(|(url, html)| (url.as_str(), 200, html.as_str()))
            .collect::<Vec<_>>();
        assemble(layout, url, title, &pages).map_err(Into::into)
    }
}
