use super::WebDriver;
use serde_json::{json, Value};
use std::{
    io::{BufRead, BufReader, Read, Write},
    net::{TcpListener, TcpStream},
    thread,
    time::Duration,
};

fn serve(stream: &mut TcpStream, method: &str, path: &str, reply: Value, status: &str) -> Value {
    stream
        .set_read_timeout(Some(Duration::from_secs(5)))
        .unwrap();
    let mut reader = BufReader::new(&mut *stream);
    let mut line = String::new();
    reader.read_line(&mut line).unwrap();
    assert_eq!(line.trim(), format!("{method} {path} HTTP/1.1"));
    let mut size = 0;
    loop {
        line.clear();
        reader.read_line(&mut line).unwrap();
        assert!(!line.is_empty());
        if line.trim().is_empty() {
            break;
        }
        if let Some(value) = line.to_ascii_lowercase().strip_prefix("content-length:") {
            size = value.trim().parse::<usize>().unwrap();
        }
    }
    let mut body = vec![0; size];
    reader.read_exact(&mut body).unwrap();
    drop(reader);
    let text = json!({"value":reply}).to_string();
    write!(stream,"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{text}",text.len()).unwrap();
    if body.is_empty() {
        Value::Null
    } else {
        serde_json::from_slice(&body).unwrap()
    }
}

#[test]
fn webdriver_local_http_uses_session_paths_and_preserves_arguments() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let worker = thread::spawn(move || {
        let mut next = |method: &str, path: &str, reply: Value, status: &str| {
            let (mut stream, _) = listener.accept().unwrap();
            serve(&mut stream, method, path, reply, status)
        };
        let request = next(
            "POST",
            "/session",
            json!({"sessionId":"fixture-session","capabilities":{}}),
            "200 OK",
        );
        assert_eq!(
            request["capabilities"]["alwaysMatch"]["browserName"],
            "chrome"
        );
        let body = next(
            "POST",
            "/session/fixture-session/execute/sync",
            json!(true),
            "200 OK",
        );
        assert_eq!(body["script"], "return arguments[0];");
        assert_eq!(body["args"], json!(["<p>林月</p>"]));
        next(
            "GET",
            "/session/fixture-session/url",
            json!("data:text/html,test"),
            "200 OK",
        );
        next(
            "GET",
            "/session/fixture-session/window/handles",
            json!(["first", "second"]),
            "200 OK",
        );
        next(
            "GET",
            "/session/fixture-session/window/handles",
            json!(["first", null]),
            "200 OK",
        );
        next(
            "POST",
            "/session/fixture-session/execute/sync",
            json!({"error":"javascript error","message":"secret-fixture"}),
            "500 Internal Server Error",
        );
        next("DELETE", "/session/fixture-session", Value::Null, "200 OK");
    });
    let page = WebDriver::connect(port, json!({"browserName":"chrome"})).unwrap();
    assert_eq!(
        page.script("return arguments[0];", vec![json!("<p>林月</p>")])
            .unwrap(),
        true
    );
    assert_eq!(page.url().unwrap(), "data:text/html,test");
    assert_eq!(page.window_count().unwrap(), 2);
    assert!(page.window_count().is_err());
    let error = page.script("throw 1;", Vec::new()).unwrap_err();
    assert!(!error.contains("secret-fixture"));
    page.quit().unwrap();
    worker.join().unwrap();
}
