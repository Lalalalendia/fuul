//! Bounded local-only HTTP transport; never expose remote error bodies or credentials.
use reqwest::{redirect::Policy, Client, Method};
use serde_json::Value;
use std::time::Duration;
use tokio::runtime::{Builder, Runtime};

type Result<T> = std::result::Result<T, String>;

const MAX_RESPONSE: usize = 32 * 1024 * 1024;

pub(super) struct LocalHttp {
    runtime: Runtime,
    client: Client,
    origin: String,
}

impl LocalHttp {
    pub fn new(port: u16) -> Result<Self> {
        if port == 0 || tokio::runtime::Handle::try_current().is_ok() {
            return Err("WebDriver requires a dedicated synchronous browser worker".into());
        }
        let runtime = Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(|_| "cannot start WebDriver transport runtime")?;
        let client = {
            let _guard = runtime.enter();
            Client::builder()
                .no_proxy()
                .redirect(Policy::none())
                .connect_timeout(Duration::from_secs(3))
                .timeout(Duration::from_secs(65))
                .build()
                .map_err(|_| "cannot create local WebDriver client")?
        };
        Ok(Self {
            runtime,
            client,
            origin: format!("http://127.0.0.1:{port}"),
        })
    }

    pub fn request(&self, method: &str, path: &str, body: Option<Value>) -> Result<Value> {
        let method =
            Method::from_bytes(method.as_bytes()).map_err(|_| "invalid WebDriver method")?;
        let mut req = self
            .client
            .request(method, format!("{}{path}", self.origin));
        if let Some(body) = body {
            req = req.json(&body);
        }
        self.runtime.block_on(async move {
            let response = req
                .send()
                .await
                .map_err(|_| "local WebDriver request failed")?;
            decode(response).await
        })
    }
}

async fn decode(mut response: reqwest::Response) -> Result<Value> {
    let status = response.status();
    if response
        .content_length()
        .is_some_and(|n| n > MAX_RESPONSE as u64)
    {
        return Err("WebDriver response exceeds limit".into());
    }
    let mut bytes = Vec::new();
    while let Some(chunk) = response
        .chunk()
        .await
        .map_err(|_| "incomplete WebDriver response")?
    {
        if chunk.len() > MAX_RESPONSE - bytes.len() {
            return Err("WebDriver response exceeds limit".into());
        }
        bytes.extend_from_slice(&chunk);
    }
    let value: Value =
        serde_json::from_slice(&bytes).map_err(|_| "invalid WebDriver JSON response")?;
    let result = value.get("value").ok_or("missing WebDriver value")?;
    if !status.is_success() || result.get("error").is_some() {
        return Err(format!(
            "WebDriver command rejected (HTTP {})",
            status.as_u16()
        ));
    }
    Ok(result.clone())
}
