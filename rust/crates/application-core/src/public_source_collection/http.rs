//! Bounded honest HTTP access. No cookies, proxy fallback, retries or redirects.
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
use reqwest::{header, redirect, Client as Http};
use std::time::Duration;

pub(super) struct Client {
    inner: Http,
    sent: bool,
}

impl Client {
    pub(super) fn new() -> Result<Self> {
        Ok(Self {
            inner: Http::builder()
                .https_only(true)
                .redirect(redirect::Policy::none())
                .timeout(Duration::from_secs(25))
                .connect_timeout(Duration::from_secs(10))
                .no_proxy()
                .user_agent("FUUL/0.1 (user-requested public chapter reader)")
                .build()?,
            sent: false,
        })
    }

    pub(super) async fn read(&mut self, url: &str) -> Result<String> {
        if self.sent {
            tokio::time::sleep(Duration::from_millis(1500)).await;
        }
        self.sent = true;
        let mut response = self.inner.get(url).send().await?;
        if response.status() != reqwest::StatusCode::OK || response.url().as_str() != url {
            return Err(format!("public source access refused: HTTP {}", response.status()).into());
        }
        let kind = response
            .headers()
            .get(header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("");
        if !(kind.starts_with("text/html") || kind.starts_with("application/xhtml+xml")) {
            return Err("non-HTML public source response".into());
        }
        const LIMIT: usize = 8 * 1024 * 1024;
        if response.content_length().is_some_and(|n| n > LIMIT as u64) {
            return Err("public source response too large".into());
        }
        let mut bytes = Vec::new();
        while let Some(chunk) = response.chunk().await? {
            if bytes.len().saturating_add(chunk.len()) > LIMIT {
                return Err("public source response too large".into());
            }
            bytes.extend_from_slice(&chunk);
        }
        let html = String::from_utf8(bytes)?;
        if html.trim().is_empty() {
            return Err("empty public source page".into());
        }
        Ok(html)
    }
}
