//! Provider request/response contracts, independent of transport, storage and UI.
pub mod catalog;
pub mod failover;
pub mod failure;
pub mod key_pool;
pub mod network;
mod network_health;
pub mod network_registry;
pub mod nonstream_response;
mod ordered_json;
mod partial_json;
pub mod quota_window;
pub mod request;
pub mod response;
pub mod scheduler;
pub mod scheduler_registry;
pub mod stream_response;

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

pub(crate) fn text(value: &serde_json::Value) -> &str {
    value.as_str().unwrap_or("")
}

pub(crate) fn truth(value: &serde_json::Value) -> bool {
    match value {
        serde_json::Value::Null => false,
        serde_json::Value::Bool(b) => *b,
        serde_json::Value::Number(n) => n.as_f64() != Some(0.0),
        serde_json::Value::String(s) => !s.is_empty(),
        serde_json::Value::Array(a) => !a.is_empty(),
        serde_json::Value::Object(o) => !o.is_empty(),
    }
}
pub mod transport;
mod transport_body;
mod transport_config;
