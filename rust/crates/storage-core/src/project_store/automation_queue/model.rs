//! Exact bounded ranges; never infer chapter identity from a title.
use crate::{project_store::advertising::AdOptions, Result};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeSet;

/// Follow the same effective-original priority as the translation worker.
pub(super) fn working_text(row: &Value) -> &str {
    let value = |field: &str| row[field].as_str().unwrap_or("");
    if !value("edited_at").trim().is_empty() {
        value("edited_source_text")
    } else if !value("normalized_source_text").trim().is_empty() {
        value("normalized_source_text")
    } else {
        value("source_text")
    }
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct BookSelection {
    pub project: i64,
    pub source: i64,
    pub first: i64,
    pub last: i64,
    pub paid: bool,
    pub delayed: bool,
    pub delay_seconds: f64,
    #[serde(default)]
    pub ads: AdOptions,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct QueueRequest {
    pub account: i64,
    pub books: Vec<BookSelection>,
}

impl BookSelection {
    fn valid(&self) -> bool {
        self.project > 0
            && self.source > 0
            && self.first > 0
            && self.last >= self.first
            && self.last <= 1_000_000
            && self.last - self.first < 32
            && self.delay_seconds.is_finite()
            && (0.0..=3600.0).contains(&self.delay_seconds)
    }
}

impl QueueRequest {
    pub fn validate(&self) -> Result<()> {
        if self.account <= 0 || self.books.is_empty() || self.books.len() > 8 {
            return Err("select 1 to 8 books of one account".into());
        }
        let mut projects = BTreeSet::new();
        let mut count = 0;
        for book in &self.books {
            if !book.valid() || !projects.insert(book.project) {
                return Err("invalid or duplicate auto-mode book/range".into());
            }
            count += book.last - book.first + 1;
        }
        if count > 128 {
            return Err("auto-mode queue exceeds 128 chapters".into());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounded_unique_book_ranges() {
        let book = BookSelection {
            project: 1,
            source: 2,
            first: 3,
            last: 34,
            paid: true,
            delayed: false,
            delay_seconds: 0.5,
            ads: AdOptions::default(),
        };
        let mut request = QueueRequest {
            account: 1,
            books: vec![book.clone()],
        };
        assert!(request.validate().is_ok());
        request.books.push(book);
        assert!(request.validate().is_err());
        request.books.pop();
        request.books[0].last = 35;
        assert!(request.validate().is_err());
        request.books[0].last = 34;
        request.books[0].delay_seconds = f64::NAN;
        assert!(request.validate().is_err());
    }
}
