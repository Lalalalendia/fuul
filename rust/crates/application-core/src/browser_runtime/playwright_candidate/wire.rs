//! Bounded JSONL wire format for the experimental local browser worker.
use serde_json::{json, Value};
use std::io::{BufRead, Read};

type Result<T> = std::result::Result<T, String>;

pub(super) const MAX_LINE: u64 = 1_048_576;

pub(super) fn validate_origin(origin: &str) -> Result<()> {
    let port = origin
        .strip_prefix("http://127.0.0.1:")
        .and_then(|value| value.parse::<u16>().ok())
        .filter(|port| *port > 0)
        .ok_or("invalid browser fixture origin")?;
    if origin != format!("http://127.0.0.1:{port}") {
        return Err("invalid browser fixture origin".into());
    }
    Ok(())
}

pub(super) fn encode(mut request: Value, id: u64) -> Result<Vec<u8>> {
    let object = request
        .as_object_mut()
        .ok_or("invalid browser worker request")?;
    if object.contains_key("id") || object.contains_key("protocol") {
        return Err("reserved browser worker request fields".into());
    }
    if object.get("op").and_then(Value::as_str).is_none() {
        return Err("missing browser worker operation".into());
    }
    object.insert("id".into(), json!(id));
    object.insert("protocol".into(), json!(1));
    let mut bytes = serde_json::to_vec(&request).map_err(|_| "invalid browser request JSON")?;
    bytes.push(b'\n');
    if bytes.len() as u64 > MAX_LINE {
        return Err("oversized browser worker request".into());
    }
    Ok(bytes)
}

pub(super) fn read(input: &mut impl BufRead) -> Result<Value> {
    let mut line = Vec::new();
    let n = input
        .take(MAX_LINE + 1)
        .read_until(b'\n', &mut line)
        .map_err(|_| "browser worker read failed")?;
    if n == 0 || n as u64 > MAX_LINE || line.last() != Some(&b'\n') {
        return Err("browser worker reply framing failed".into());
    }
    serde_json::from_slice(&line).map_err(|_| "invalid browser worker reply JSON".into())
}

pub(super) fn receipt(mut reply: Value, id: u64) -> Result<Value> {
    let object = reply
        .as_object_mut()
        .ok_or("invalid browser worker receipt")?;
    if object.len() != 2 || object.get("id").and_then(Value::as_u64) != Some(id) {
        return Err("browser worker result not confirmed".into());
    }
    object
        .remove("result")
        .ok_or_else(|| "browser worker result not confirmed".into())
}

#[cfg(test)]
mod tests {
    use super::{encode, read, receipt, validate_origin, MAX_LINE};
    use serde_json::json;
    use std::io::Cursor;

    #[test]
    fn only_canonical_loopback_origins() {
        assert!(validate_origin("http://127.0.0.1:1234").is_ok());
        for origin in [
            "https://127.0.0.1:1234",
            "http://localhost:1234",
            "http://127.0.0.1:0",
            "http://127.0.0.1:01234",
            "http://127.0.0.1:1234/",
            "http://127.0.0.1:1234@elsewhere.test",
        ] {
            assert!(validate_origin(origin).is_err());
        }
    }

    #[test]
    fn strict_request_framing() {
        let bytes = encode(json!({"op":"read"}), 3).unwrap();
        assert_eq!(
            read(&mut Cursor::new(bytes)).unwrap(),
            json!({"id":3,"protocol":1,"op":"read"})
        );
        assert!(encode(json!({"id":3,"op":"read"}), 4).is_err());
        assert!(encode(json!({"protocol":1,"op":"read"}), 4).is_err());
        assert!(encode(json!({"op":"read","text":"x".repeat(MAX_LINE as usize)}), 4).is_err());
        assert!(read(&mut Cursor::new(b"{}\n")).is_ok());
        assert!(read(&mut Cursor::new(b"{}")).is_err());
        assert!(read(&mut Cursor::new(vec![b'x'; MAX_LINE as usize + 1])).is_err());
    }

    #[test]
    fn reject_ambiguous_or_mismatched_receipts() {
        assert_eq!(
            receipt(json!({"id":3,"result":{"text":null}}), 3).unwrap(),
            json!({"text":null})
        );
        for reply in [
            json!({"id":2,"result":true}),
            json!({"id":3,"fatal":"timeout"}),
            json!({"id":3,"result":true,"fatal":"timeout"}),
            json!({"id":3}),
        ] {
            assert!(receipt(reply, 3).is_err());
        }
    }
}
