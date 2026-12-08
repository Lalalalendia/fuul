//! Complete JSON response or explicit recovery from a physically interrupted body.
use crate::{
    partial_json,
    response::{finish_answer, End, Failure, Kind, Response},
    text, truth,
};
use serde_json::Value;

pub fn decode(bytes: &[u8], end: End, content_length: Option<usize>) -> Response {
    if end != End::Eof {
        return interrupted(bytes, end);
    }
    let raw = bytes.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(bytes);
    match serde_json::from_slice::<Value>(raw) {
        Ok(value) => complete(&value),
        Err(_) => invalid(bytes, content_length),
    }
}

fn interrupted(bytes: &[u8], end: End) -> Response {
    let answer = partial_json::extract(&String::from_utf8_lossy(bytes));
    let failure = if !answer.is_empty() {
        let reason = if end == End::Stalled {
            "TRANSPORT_STALLED"
        } else {
            "TRANSPORT_TRUNCATED"
        };
        Failure::partial(answer, Some(reason.into()))
    } else if end == End::Stalled {
        Failure::network(10.0, Some("RESPONSE_BODY"))
    } else {
        Failure::network(10.0, None)
    };
    Response::Failed(failure)
}

fn invalid(bytes: &[u8], content_length: Option<usize>) -> Response {
    let raw = String::from_utf8_lossy(bytes);
    let answer = partial_json::extract(&raw);
    let truncated = content_length.is_some_and(|n| n > bytes.len())
        || (!answer.is_empty()
            && raw.trim_start().starts_with(['{', '['])
            && !raw.trim_end().ends_with(['}', ']']));
    let failure = if truncated && !answer.is_empty() {
        Failure::partial(answer, Some("TRANSPORT_TRUNCATED".into()))
    } else if truncated {
        Failure::network(10.0, None)
    } else {
        Failure::new(Kind::Validation)
    };
    Response::Failed(failure)
}

fn complete(data: &Value) -> Response {
    if !data.is_object() {
        return Response::Failed(Failure::new(Kind::ApiError));
    }
    if truth(&data["promptFeedback"]["blockReason"]) {
        return Response::Failed(Failure::new(Kind::ContentFilter));
    }
    let Some(candidate) = data["candidates"].as_array().and_then(|v| v.first()) else {
        return Response::Complete(String::new());
    };
    let answer = candidate["content"]["parts"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|part| part["thought"] != Value::Bool(true))
        .map(|part| text(&part["text"]))
        .collect::<String>();
    let reason = candidate["finishReason"].as_str().map(str::to_owned);
    finish_answer(answer, reason)
}
