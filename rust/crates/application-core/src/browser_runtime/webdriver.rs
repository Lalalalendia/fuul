//! Small W3C WebDriver client. Every HTTP request goes to one owned loopback port.
mod http;
mod session;

use http::LocalHttp;
use serde_json::{json, Value};

pub(super) type Result<T> = std::result::Result<T, String>;

pub struct WebDriver {
    http: LocalHttp,
    id: String,
}

impl WebDriver {
    pub(super) fn connect(port: u16, capabilities: Value) -> Result<Self> {
        let http = LocalHttp::new(port)?;
        let result = http.request(
            "POST",
            "/session",
            Some(json!({
                "capabilities":{"alwaysMatch":capabilities}
            })),
        )?;
        let id = result["sessionId"]
            .as_str()
            .ok_or("missing WebDriver session ID")?;
        if id.is_empty()
            || id.len() > 128
            || !id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
        {
            return Err("invalid WebDriver session identity".into());
        }
        Ok(Self {
            http,
            id: id.to_owned(),
        })
    }

    fn call(&self, method: &str, endpoint: &str, body: Option<Value>) -> Result<Value> {
        self.http
            .request(method, &format!("/session/{}{}", self.id, endpoint), body)
    }

    pub(super) fn quit(&self) -> Result<()> {
        self.call("DELETE", "", None)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests;
