//! Validated provider deadlines and explicit proxy configuration.
//! Do not turn malformed proxy settings into an unintended direct request.
use crate::{text, truth, Result};
use reqwest::{Client, Proxy, Url};
use serde_json::Value;
use std::time::Duration;

pub(crate) struct Config {
    pub(crate) total: Duration,
    pub(crate) idle: Duration,
    pub(crate) heartbeat: Duration,
}

fn number(value: &Value) -> Option<f64> {
    value
        .as_f64()
        .or_else(|| value.as_str().and_then(|s| s.trim().parse().ok()))
        .filter(|n| n.is_finite())
}

fn duration(seconds: f64) -> Result<Duration> {
    Duration::try_from_secs_f64(seconds)
        .ok()
        .filter(|d| !d.is_zero())
        .ok_or_else(|| "invalid transport timeout".into())
}

impl Config {
    pub(crate) fn new(provider: &Value) -> Result<Self> {
        let total = number(&provider["base_timeout"]).unwrap_or(600.0);
        let idle = number(&provider["stream_idle_timeout"])
            .filter(|n| *n > 0.0)
            .unwrap_or(120.0)
            .min(total);
        let heartbeat = number(&provider["stream_log_interval"])
            .unwrap_or(10.0)
            .max(1.0);
        Ok(Self {
            total: duration(total)?,
            idle: duration(idle)?,
            heartbeat: duration(heartbeat)?,
        })
    }

    pub(crate) fn client(&self, proxy: &Value) -> Result<Client> {
        let mut builder = Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .http1_only()
            .read_timeout(self.idle)
            .timeout(self.total);
        if truth(&proxy["enabled"]) {
            builder = builder.proxy(explicit_proxy(proxy)?);
        }
        // Do not surface reqwest builder messages: they may contain proxy credentials.
        builder
            .build()
            .map_err(|_| "failed to initialize HTTP/TLS client".into())
    }
}

fn explicit_proxy(config: &Value) -> Result<Proxy> {
    let kind = config["type"].as_str().unwrap_or("SOCKS5").to_lowercase();
    let scheme = match kind.as_str() {
        "socks5" | "socks5h" => "socks5h",
        "socks4" | "socks4a" => "socks4a",
        "http" => "http",
        "https" => "https",
        _ => return Err("unsupported proxy type".into()),
    };
    let host = text(&config["host"]).trim();
    if host.is_empty() || host.contains(['/', '@', '?', '#', '\\']) {
        return Err("invalid proxy host".into());
    }
    let port = config["port"]
        .as_u64()
        .or_else(|| text(&config["port"]).trim().parse().ok())
        .and_then(|n| u16::try_from(n).ok())
        .filter(|n| *n > 0)
        .ok_or("invalid proxy port")?;
    let mut url =
        Url::parse(&format!("{scheme}://localhost")).map_err(|_| "invalid proxy scheme")?;
    url.set_host(Some(host)).map_err(|_| "invalid proxy host")?;
    url.set_port(Some(port)).map_err(|_| "invalid proxy port")?;
    let mut proxy = Proxy::all(url).map_err(|_| "invalid proxy settings")?;
    let user = text(&config["user"]);
    let pass = text(&config["pass"]);
    if !user.is_empty() && !pass.is_empty() {
        proxy = proxy.basic_auth(user, pass);
    }
    Ok(proxy)
}
