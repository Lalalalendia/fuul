//! Decode complete objects from JSON arrays, wrappers and partial JSONL tails.
use serde_json::Value;

fn whole(value: Value) -> Option<Vec<Value>> {
    match value {
        Value::Array(items) => Some(items),
        Value::Object(ref object) if object.get("repairs").is_some_and(Value::is_array) => {
            object.get("repairs").and_then(Value::as_array).cloned()
        }
        Value::Object(ref object) if object.contains_key("debt_id") => Some(vec![value]),
        _ => None,
    }
}

fn sequence(mut source: &str) -> Vec<Value> {
    let mut items = Vec::new();
    loop {
        source = source.trim_start_matches(|c: char| c.is_whitespace() || c == ',');
        if source.is_empty() {
            break;
        }
        let mut stream = serde_json::Deserializer::from_str(source).into_iter::<Value>();
        match stream.next() {
            Some(Ok(value)) => {
                if value.is_object() {
                    items.push(value);
                }
                source = &source[stream.byte_offset()..];
            }
            _ => {
                let Some(next) = source
                    .char_indices()
                    .skip(1)
                    .find_map(|(i, c)| (c == '{').then_some(i))
                else {
                    break;
                };
                source = &source[next..];
            }
        }
    }
    items
}

pub(super) fn decode(raw: &str) -> Vec<Value> {
    let mut text = raw.trim().to_owned();
    if text.starts_with("```") {
        text = text
            .replacen("```jsonl", "", 1)
            .replacen("```json", "", 1)
            .replace("```", "")
            .trim()
            .to_owned();
    }
    if let Ok(value) = serde_json::from_str(&text) {
        if let Some(items) = whole(value) {
            return items;
        }
    }
    let items = sequence(&text);
    if items.is_empty() {
        text.lines()
            .filter_map(|line| serde_json::from_str(line.trim().trim_end_matches(',')).ok())
            .collect()
    } else {
        items
    }
}
