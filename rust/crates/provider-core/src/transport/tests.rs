//! Local real HTTP sockets. Never call external providers or use real keys.
use super::{Cancellation, GeminiClient};
use crate::request;
use serde_json::{json, Value};
use std::time::Duration;
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::{TcpListener, TcpStream},
    task::JoinHandle,
    time,
};

const KEY: &str = "synthetic-transport-key";

async fn read_request(socket: &mut TcpStream) -> Vec<u8> {
    let mut bytes = Vec::new();
    let header_end = loop {
        let mut chunk = [0; 1024];
        let count = socket.read(&mut chunk).await.unwrap();
        assert!(count > 0);
        bytes.extend_from_slice(&chunk[..count]);
        if let Some(i) = bytes.windows(4).position(|w| w == b"\r\n\r\n") {
            break i + 4;
        }
        assert!(bytes.len() < 64 * 1024);
    };
    let head = String::from_utf8_lossy(&bytes[..header_end]).to_lowercase();
    let length: usize = head
        .lines()
        .find_map(|line| line.strip_prefix("content-length:"))
        .unwrap()
        .trim()
        .parse()
        .unwrap();
    assert!(head.starts_with("post /v1beta/models/gemini-test:"));
    assert!(head.contains(&format!("x-goog-api-key: {KEY}")));
    assert!(!head.lines().next().unwrap().contains(KEY));
    while bytes.len() < header_end + length {
        let mut chunk = [0; 1024];
        let count = socket.read(&mut chunk).await.unwrap();
        assert!(count > 0);
        bytes.extend_from_slice(&chunk[..count]);
    }
    let body: Value = serde_json::from_slice(&bytes[header_end..header_end + length]).unwrap();
    assert_eq!(body["contents"][0]["parts"][0]["text"], "synthetic prompt");
    bytes
}

async fn server(response: Vec<u8>, pause: Duration) -> (String, JoinHandle<()>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!(
        "http://{}/v1beta/models/gemini-test",
        listener.local_addr().unwrap()
    );
    let task = tokio::spawn(async move {
        let (mut socket, _) = listener.accept().await.unwrap();
        read_request(&mut socket).await;
        socket.write_all(&response).await.unwrap();
        if !pause.is_zero() {
            time::sleep(pause).await;
        }
    });
    (url, task)
}

fn response(status: &str, body: &str, length: usize, extra: &str) -> Vec<u8> {
    format!("HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {length}\r\nConnection: close\r\n{extra}\r\n{body}").into_bytes()
}

async fn call(
    raw: Vec<u8>,
    stream: bool,
    pause: Duration,
    idle: f64,
    cancel: Cancellation,
) -> (super::Attempt, Vec<Value>) {
    let provider = json!({"base_timeout":5.0,"stream_idle_timeout":idle});
    let settings = json!({"stream":stream,"prompt":"synthetic prompt"});
    let model = json!({"id":"gemini-test","min_thinking_budget":false});
    let client = GeminiClient::new(&provider, &json!({})).unwrap();
    let (url, task) = server(raw, pause).await;
    let mut req = request::build(&model, &provider, &settings, KEY).unwrap();
    let op = if stream {
        "streamGenerateContent"
    } else {
        "generateContent"
    };
    req.url = format!("{url}:{op}");
    let mut events = Vec::new();
    let attempt = time::timeout(
        Duration::from_secs(8),
        client.execute(req, "gemini-test", stream, &cancel, &mut |event| {
            events.push(event)
        }),
    )
    .await
    .unwrap()
    .unwrap();
    if task.is_finished() {
        task.await.unwrap();
    } else {
        task.abort();
        let result = task.await;
        if let Err(error) = result {
            assert!(error.is_cancelled(), "loopback task failed");
        }
    }
    assert!(!serde_json::to_string(&events).unwrap().contains(KEY));
    (attempt, events)
}

fn frame(text: &str, finish: Option<&str>) -> String {
    let mut candidate = json!({"content":{"parts":[{"text":text}]}});
    if let Some(reason) = finish {
        candidate["finishReason"] = json!(reason);
    }
    json!({"candidates":[candidate]}).to_string()
}

#[tokio::test]
async fn complete_real_http_stream() {
    let body = format!(
        "[{},{}]",
        frame("中文 ", None),
        frame("answer", Some("STOP"))
    );
    let (attempt, events) = call(
        response("200 OK", &body, body.len(), ""),
        true,
        Duration::ZERO,
        2.0,
        Cancellation::default(),
    )
    .await;
    assert_eq!(attempt.http_status, Some(200));
    assert!(attempt.auth_verified);
    assert_eq!(attempt.outcome, json!({"status":"ok","text":"中文 answer"}));
    assert_eq!(events[0]["stage"], "API_STARTED");
    assert_eq!(events[1]["stage"], "RESPONSE_HEADERS");
    assert!(events.iter().any(|e| e["stage"] == "FIRST_RESPONSE"));
}

#[tokio::test]
async fn response_503_and_redirect_are_not_retried() {
    let body = r#"{"error":{"message":"busy","status":"UNAVAILABLE","details":[{"reason":"MODEL_OVERLOADED"}]}}"#;
    let (attempt, _) = call(
        response("503 Service Unavailable", body, body.len(), ""),
        true,
        Duration::ZERO,
        2.0,
        Cancellation::default(),
    )
    .await;
    assert_eq!(attempt.http_status, Some(503));
    assert!(!attempt.auth_verified);
    assert_eq!(attempt.outcome["kind"], "PROVIDER_UNAVAILABLE");
    assert_eq!(attempt.outcome["provider_reason"], "MODEL_OVERLOADED");
    let (attempt, _) = call(
        response("302 Found", "", 0, "Location: http://127.0.0.1:1/leak\r\n"),
        false,
        Duration::ZERO,
        2.0,
        Cancellation::default(),
    )
    .await;
    assert_eq!(attempt.http_status, Some(302));
    assert_eq!(attempt.outcome["kind"], "API_ERROR");
}

#[tokio::test]
async fn partial_stream_survives_read_timeout() {
    let body = format!("[{},", frame("received", None));
    let (attempt, _) = call(
        response("200 OK", &body, body.len() + 100, ""),
        true,
        Duration::from_secs(2),
        0.15,
        Cancellation::default(),
    )
    .await;
    assert!(attempt.auth_verified);
    assert_eq!(attempt.outcome["kind"], "PARTIAL_GENERATION");
    assert_eq!(attempt.outcome["reason"], "TRANSPORT_STALLED");
    assert_eq!(attempt.outcome["partial_text"], "received");
}

#[tokio::test]
async fn nonstream_truncation_survives_socket_close() {
    let body = r#"{"candidates":[{"content":{"parts":[{"text":"already received"#;
    let (attempt, _) = call(
        response("200 OK", body, body.len() + 100, ""),
        false,
        Duration::ZERO,
        2.0,
        Cancellation::default(),
    )
    .await;
    assert_eq!(attempt.outcome["kind"], "PARTIAL_GENERATION");
    assert_eq!(attempt.outcome["reason"], "TRANSPORT_TRUNCATED");
    assert_eq!(attempt.outcome["partial_text"], "already received");
}

#[tokio::test]
async fn cancellation_prevents_waiting_on_body() {
    let cancel = Cancellation::default();
    let signal = cancel.clone();
    tokio::spawn(async move {
        time::sleep(Duration::from_millis(120)).await;
        signal.cancel();
    });
    let body = format!("[{},", frame("received", None));
    let (attempt, _) = call(
        response("200 OK", &body, body.len() + 100, ""),
        true,
        Duration::from_secs(2),
        3.0,
        cancel,
    )
    .await;
    assert_eq!(attempt.outcome["kind"], "CANCEL");
}

#[tokio::test]
async fn invalid_proxy_and_pre_cancelled_call_fail_closed() {
    let provider = json!({});
    assert!(GeminiClient::new(
        &provider,
        &json!({"enabled":true,"type":"SOCKS5","host":"","port":1080})
    )
    .is_err());
    let client = GeminiClient::new(&provider, &json!({})).unwrap();
    let cancel = Cancellation::default();
    cancel.cancel();
    let result = client
        .generate(
            &json!({"id":"gemini-test"}),
            &json!({}),
            KEY,
            &cancel,
            &mut |_| panic!("cancelled before request"),
        )
        .await
        .unwrap();
    assert_eq!(result.outcome["kind"], "CANCEL");
    assert!(result.http_status.is_none());
}

#[tokio::test]
async fn transport_future_can_be_scheduled_on_worker_threads() {
    fn assert_send<T: Send>(_: T) {}
    let client = GeminiClient::new(&json!({}), &json!({})).unwrap();
    let model = json!({"id":"gemini-test"});
    let settings = json!({});
    let cancel = Cancellation::default();
    let mut observer = |_| {};
    assert_send(client.generate(&model, &settings, KEY, &cancel, &mut observer));
}
