//! Recover complete top-level JSON entries only, never invent a suffix.
use crate::{
    book_text::{trim, Result},
    epub_batch::clean_provider,
    glossary_discovery::{parse_object, OrderedObject},
};
use serde::de::DeserializeOwned;
use serde_json::Value;

fn prefix<T: DeserializeOwned>(text: &str) -> Option<(T, &str)> {
    let text = text.trim_start_matches(char::is_whitespace);
    let mut stream = serde_json::Deserializer::from_str(text).into_iter::<T>();
    let value = stream.next()?.ok()?;
    Some((value, &text[stream.byte_offset()..]))
}

fn entry(text: &str) -> Option<((String, Value), &str)> {
    let (key, rest) = prefix::<String>(text)?;
    let rest = rest
        .trim_start_matches(char::is_whitespace)
        .strip_prefix(':')?;
    let (value, rest) = prefix::<Value>(rest)?;
    Some(((key, value), rest))
}

fn salvage(raw: &str) -> Result<OrderedObject> {
    let mut rest = trim(raw)
        .strip_prefix('{')
        .ok_or("partial glossary reply is not a JSON object")?;
    let mut entries: OrderedObject = Vec::new();
    while let Some(((key, value), tail)) = entry(rest) {
        if let Some((_, old)) = entries.iter_mut().find(|(existing, _)| *existing == key) {
            *old = value;
        } else {
            entries.push((key, value));
        }
        let Some(next) = tail
            .trim_start_matches(char::is_whitespace)
            .strip_prefix(',')
        else {
            break;
        };
        rest = next;
    }
    if entries.is_empty() {
        return Err("partial glossary reply contains no complete entries".into());
    }
    Ok(entries)
}

/// A network-interrupted response is deliberately not salvaged, even if it
/// contains an apparently complete prefix. Other truncated JSON may be used.
pub fn decode_reply(
    raw: &str,
    partial: bool,
    network_partial: bool,
) -> Result<(OrderedObject, bool)> {
    if network_partial {
        return Err("network partial glossary reply".into());
    }
    let text = clean_provider(raw, false);
    match parse_object(&text) {
        Ok(entries) => Ok((entries, partial)),
        Err(_) => Ok((salvage(&text)?, true)),
    }
}
