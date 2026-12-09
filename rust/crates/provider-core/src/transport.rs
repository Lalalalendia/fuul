//! Real, reusable Gemini HTTP client. A call is exactly one attempt.
//! The caller owns provider-start accounting and retry/failover decisions.
use crate::{
    request::{self, Request},
    response::End,
    text,
    transport_body::Body,
    transport_config::Config,
};
use reqwest::{
    header::{HeaderMap, HeaderValue, CONTENT_TYPE},
    Client, Response,
};
use serde_json::{json, Value};
use std::{error::Error, fmt};
use tokio::{sync::watch, time};

#[derive(Debug)]
pub struct TransportError(&'static str);

impl fmt::Display for TransportError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.0)
    }
}

impl Error for TransportError {}

pub type TransportResult<T> = std::result::Result<T, TransportError>;

#[derive(Clone)]
pub struct Cancellation {
    signal: watch::Sender<bool>,
}

impl Default for Cancellation {
    fn default() -> Self {
        Self {
            signal: watch::channel(false).0,
        }
    }
}

impl Cancellation {
    pub fn cancel(&self) {
        self.signal.send_replace(true);
    }

    pub fn is_cancelled(&self) -> bool {
        *self.signal.borrow()
    }

    async fn cancelled(&self) {
        let mut rx = self.signal.subscribe();
        let _ = rx.wait_for(|cancelled| *cancelled).await;
    }
}

pub struct Attempt {
    pub http_status: Option<u16>,
    pub auth_verified: bool,
    pub outcome: Value,
}

impl Attempt {
    fn new(status: Option<u16>, outcome: Value) -> Self {
        Self {
            http_status: status,
            auth_verified: status == Some(200),
            outcome,
        }
    }
}

/// Validated production request. The URL and credentials cannot be modified
/// by the application after preparation.
pub struct PreparedRequest {
    request: Request,
    model: String,
    stream: bool,
}

pub struct GeminiClient {
    client: Client,
    config: Config,
    provider: Value,
}

impl GeminiClient {
    /// Reuse this client for the same provider/proxy configuration. Rebuild
    /// on config changes; never reuse an old direct connection for a new proxy.
    pub fn new(provider: &Value, proxy: &Value) -> TransportResult<Self> {
        let config =
            Config::new(provider).map_err(|_| TransportError("invalid provider timeouts"))?;
        Ok(Self {
            client: config
                .client(proxy)
                .map_err(|_| TransportError("invalid proxy or HTTP/TLS configuration"))?,
            config,
            provider: provider.clone(),
        })
    }

    /// Production URLs are built internally, never taken from caller input.
    /// No logs contain the API key, prompt, raw answer or proxy credentials.
    pub async fn generate(
        &self,
        model: &Value,
        settings: &Value,
        api_key: &str,
        cancel: &Cancellation,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> TransportResult<Attempt> {
        let prepared = self.prepare(model, settings, api_key)?;
        self.send_prepared(prepared, cancel, observer).await
    }

    pub fn prepare(
        &self,
        model: &Value,
        settings: &Value,
        api_key: &str,
    ) -> TransportResult<PreparedRequest> {
        let request = request::build(model, &self.provider, settings, api_key)
            .map_err(|_| TransportError("invalid Gemini request configuration"))?;
        headers(&request)?;
        Ok(PreparedRequest {
            request,
            model: text(&model["id"]).to_owned(),
            stream: settings["stream"].as_bool().unwrap_or(true),
        })
    }

    pub async fn send_prepared(
        &self,
        prepared: PreparedRequest,
        cancel: &Cancellation,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> TransportResult<Attempt> {
        self.execute(
            prepared.request,
            &prepared.model,
            prepared.stream,
            cancel,
            observer,
        )
        .await
    }

    async fn execute(
        &self,
        req: Request,
        model: &str,
        stream: bool,
        cancel: &Cancellation,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> TransportResult<Attempt> {
        if cancel.is_cancelled() {
            return Ok(cancelled(None));
        }
        let headers = headers(&req)?;
        observer(json!({"stage":"API_STARTED"}));
        let send = self
            .client
            .post(req.url)
            .headers(headers)
            .json(&req.payload)
            .timeout(self.config.total)
            .send();
        let response = tokio::select! {
            biased;
            _ = cancel.cancelled() => return Ok(cancelled(None)),
            result = send => match result {
                Ok(response) => response,
                Err(error) => return Ok(Attempt::new(None,request_failure(&error))),
            }
        };
        let status = response.status().as_u16();
        observer(json!({"stage":"RESPONSE_HEADERS","http_status":status,
            "auth_verified":status==200}));
        Ok(self
            .consume(response, model, stream, cancel, observer)
            .await)
    }

    async fn consume(
        &self,
        mut response: Response,
        model: &str,
        stream: bool,
        cancel: &Cancellation,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Attempt {
        let status = response.status().as_u16();
        let mut body = Body::new(status, model, stream, response.content_length());
        let mut first = true;
        let mut heartbeat = time::interval(self.config.heartbeat);
        heartbeat.set_missed_tick_behavior(time::MissedTickBehavior::Delay);
        heartbeat.tick().await;
        let end = loop {
            let read = time::timeout(self.config.idle, response.chunk());
            tokio::pin!(read);
            let result = loop {
                tokio::select! {
                    biased;
                    _ = cancel.cancelled() => return cancelled(Some(status)),
                    result = &mut read => break result,
                    _ = heartbeat.tick() => observer(json!({"stage":"PROGRESS","counts":body.progress()})),
                }
            };
            match result {
                Ok(Ok(Some(chunk))) => {
                    if first && !chunk.is_empty() {
                        first = false;
                        observer(json!({"stage":"FIRST_RESPONSE","frame_bytes":chunk.len()}));
                    }
                    if !body.push(&chunk) {
                        break End::Eof;
                    }
                }
                Ok(Ok(None)) => break End::Eof,
                Err(_) => break End::Stalled,
                Ok(Err(error)) if error.is_timeout() => break End::Stalled,
                Ok(Err(_)) => break End::NetworkError,
            }
        };
        let counts = body.progress();
        let mut outcome = body.finish(end);
        if end == End::Stalled {
            outcome["availability_scope"] = json!("unknown");
        }
        let stage = if outcome["status"] == "ok" {
            "API_FINISHED"
        } else {
            "API_FAILED"
        };
        observer(json!({"stage":stage,"counts":counts}));
        Attempt::new(Some(status), outcome)
    }
}

fn headers(req: &Request) -> TransportResult<HeaderMap> {
    let mut key = HeaderValue::from_str(text(&req.headers["x-goog-api-key"]))
        .map_err(|_| TransportError("invalid API-key header"))?;
    key.set_sensitive(true);
    let mut headers = HeaderMap::new();
    headers.insert(CONTENT_TYPE, HeaderValue::from_static("application/json"));
    headers.insert("x-goog-api-key", key);
    Ok(headers)
}

fn cancelled(status: Option<u16>) -> Attempt {
    Attempt::new(status, json!({"status":"error","kind":"CANCEL"}))
}

fn request_failure(error: &reqwest::Error) -> Value {
    if error.is_timeout() {
        return json!({"status":"error","kind":"NETWORK","delay_seconds":10.0,
            "transport_stage":"API_STARTED","availability_scope":"unknown"});
    }
    let stage = failure_stage(error);
    json!({"status":"error","kind":"NETWORK","delay_seconds":30.0,"failure_stage":stage})
}

fn failure_stage(error: &reqwest::Error) -> &'static str {
    // Inspect causes privately; never emit the raw error, URL or credential.
    let mut source = error.source();
    while let Some(cause) = source {
        let message = cause.to_string().to_lowercase();
        if message.contains("dns") || message.contains("getaddrinfo") {
            return "DNS_FAILED";
        }
        if ["tls", "ssl", "certificate"]
            .iter()
            .any(|needle| message.contains(needle))
        {
            return "TLS_FAILED";
        }
        source = cause.source();
    }
    if error.is_connect() {
        "CONNECT_FAILED"
    } else {
        "TRANSPORT_FAILED"
    }
}

#[cfg(test)]
mod tests;
