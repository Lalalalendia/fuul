//! Explicit public HTTPS reads for supported source layouts.
mod dynamic_catalog;
mod http;
mod identity;

use fuul_source_core::reader_page::{
    assemble, assemble_catalog, catalog_urls, next_physical_page, page_limit, parse, parse_toc,
    ReaderPage, TocEntry,
};
pub use identity::Book;
use serde_json::{json, Value};
use std::path::PathBuf;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

pub struct Reader {
    client: http::Client,
    book: Book,
    driver: Option<PathBuf>,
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
        Ok(Self {
            client: http::Client::new()?,
            book,
            driver,
        })
    }

    async fn catalog(&mut self) -> Result<Vec<TocEntry>> {
        if let Some(driver) = self.driver.clone() {
            let book = self.book.clone();
            return dynamic_catalog::capture_async(book, driver)
                .await
                .map_err(Into::into);
        }
        let html = self.client.read(&self.book.toc_url()).await?;
        if self.book.layout() == "qidiy" {
            self.qidiy_toc(html).await
        } else {
            parse_toc(self.book.layout(), self.book.id(), &html, 5000)
                .map_err(|error| format!("catalog refused: {error:?}").into())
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

    pub async fn chapter(&mut self, entry: &Value) -> Result<ReaderPage> {
        let url = entry["url"].as_str().ok_or("missing chapter URL")?;
        let title = entry["title"].as_str().ok_or("missing chapter title")?;
        self.book.check_chapter(url)?;
        let layout = self.book.layout();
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
