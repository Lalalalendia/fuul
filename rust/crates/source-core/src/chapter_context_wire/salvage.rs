//! Recover independent, complete root entries. Never manufacture missing JSON.
use crate::book_text::Result;
use serde::de::DeserializeOwned;
use serde_json::{Map, Value};

fn prefix<T: DeserializeOwned>(text: &str) -> Option<(T, &str)> {
    let text = text.trim_start_matches(char::is_whitespace);
    let mut stream = serde_json::Deserializer::from_str(text).into_iter::<T>();
    let value = stream.next()?.ok()?;
    Some((value, &text[stream.byte_offset()..]))
}

fn boundary(text: &str) -> Option<usize> {
    if !matches!(text.as_bytes().first(), Some(b'{' | b'[')) {
        return prefix::<Value>(text).map(|(_, rest)| text.len() - rest.len());
    }
    let mut stack = Vec::new();
    let mut quoted = false;
    let mut escaped = false;
    for (index, ch) in text.bytes().enumerate() {
        if quoted {
            if escaped {
                escaped = false;
            } else if ch == b'\\' {
                escaped = true;
            } else if ch == b'"' {
                quoted = false;
            }
            continue;
        }
        match ch {
            b'"' => quoted = true,
            b'{' => stack.push(b'}'),
            b'[' => stack.push(b']'),
            b'}' | b']' => {
                if stack.pop() != Some(ch) {
                    return None;
                }
                if stack.is_empty() {
                    return Some(index + 1);
                }
            }
            _ => {}
        }
    }
    None
}

fn entry(text: &str) -> Option<(String, Option<Value>, &str)> {
    let (key, tail) = prefix::<String>(text)?;
    let value = tail.trim_start().strip_prefix(':')?.trim_start();
    let end = boundary(value)?;
    let parsed = serde_json::from_str::<Value>(&value[..end]).ok();
    Some((key, parsed, &value[end..]))
}

pub(super) fn salvage(text: &str) -> Result<Value> {
    let mut tail = text
        .trim()
        .strip_prefix('{')
        .ok_or("partial context is not a JSON object")?;
    let mut out = Map::new();
    while let Some((key, parsed, next)) = entry(tail) {
        if let Some(value) = parsed {
            out.insert(key, value);
        }
        let next = next.trim_start();
        // Preserve the original recovery behavior after a malformed first entry.
        if out.is_empty() {
            tail = next;
        } else if let Some(rest) = next.strip_prefix(',') {
            tail = rest;
        } else {
            break;
        }
    }
    if out.is_empty() {
        return Err("partial context contains no complete root entries".into());
    }
    Ok(Value::Object(out))
}
