//! Explicit public HTTPS reads for the three already ported source layouts.
mod http;
mod identity;

use fuul_source_core::reader_page::{assemble, next_physical_page, parse, parse_toc, ReaderPage};
pub use identity::Book;
use serde_json::{json, Value};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

pub struct Reader {
    client: http::Client,
    book: Book,
}

impl Reader {
    pub fn new(book: Book) -> Result<Self> {
        Ok(Self {
            client: http::Client::new()?,
            book,
        })
    }

    pub async fn toc(&mut self) -> Result<Vec<Value>> {
        let html = self.client.read(&self.book.toc_url()).await?;
        let rows = parse_toc(self.book.layout(), self.book.id(), &html, 5000)
            .map_err(|error| format!("catalog refused: {error:?}"))?;
        Ok(rows
            .into_iter()
            .enumerate()
            .map(|(i, row)| json!({"index":i+1,"title":row.title,"url":row.url}))
            .collect())
    }

    pub async fn chapter(&mut self, entry: &Value) -> Result<ReaderPage> {
        let url = entry["url"].as_str().ok_or("missing chapter URL")?;
        let title = entry["title"].as_str().ok_or("missing chapter title")?;
        self.book.check_chapter(url)?;
        let layout = self.book.layout();
        let first = self.client.read(url).await?;
        parse(layout, &first, title).map_err(|error| error.reason())?;
        let next = next_physical_page(layout, url, &first)?;
        let second = if let Some(next) = &next {
            Some(self.client.read(next).await?)
        } else {
            None
        };
        let mut pages = vec![(url, 200, first.as_str())];
        if let (Some(next), Some(html)) = (&next, &second) {
            pages.push((next.as_str(), 200, html.as_str()));
        }
        assemble(layout, url, title, &pages).map_err(Into::into)
    }
}
