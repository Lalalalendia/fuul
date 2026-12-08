//! Gemini streamGenerateContent uses incremental JSON objects in an array,
//! without alt=sse. Preserve Python's frame and terminal-finish semantics.
use crate::{
    failure::first_stream_reason,
    response::{finish_answer, End, Failure, Kind, Response},
    text, truth,
};
use serde_json::{json, Value};

#[derive(Default)]
struct Progress {
    frames: usize,
    bytes: usize,
    objects: usize,
    candidates: usize,
    parts: usize,
    text_parts: usize,
    answer_chars: usize,
    thought_chars: usize,
    tseg_count: usize,
    usage: Value,
}

pub struct Decoder {
    model: String,
    pending_utf8: Vec<u8>,
    buffer: String,
    answer: String,
    finish_reason: Option<String>,
    tseg_tail: String,
    progress: Progress,
    terminal: Option<Failure>,
}

impl Decoder {
    pub fn new(model: &str) -> Self {
        Self {
            model: model.to_owned(),
            pending_utf8: Vec::new(),
            buffer: String::new(),
            answer: String::new(),
            finish_reason: None,
            tseg_tail: String::new(),
            progress: Progress::default(),
            terminal: None,
        }
    }

    /// False means a terminal error was encountered; caller must stop reading.
    pub fn push(&mut self, bytes: &[u8]) -> bool {
        if self.terminal.is_some() {
            return false;
        }
        if bytes.is_empty() {
            return true;
        }
        self.progress.frames += 1;
        self.progress.bytes += bytes.len();
        if !self.append_utf8(bytes) {
            self.terminal = Some(Failure::new(Kind::ApiError));
            return false;
        }
        if self.buffer.trim().starts_with('[') {
            self.buffer = self.buffer.trim()[1..].to_owned();
        }
        self.parse_available();
        self.terminal.is_none()
    }

    fn append_utf8(&mut self, bytes: &[u8]) -> bool {
        self.pending_utf8.extend_from_slice(bytes);
        let valid = match std::str::from_utf8(&self.pending_utf8) {
            Ok(_) => self.pending_utf8.len(),
            Err(err) if err.error_len().is_none() => err.valid_up_to(),
            Err(_) => return false,
        };
        // valid_up_to guarantees that this prefix is complete UTF-8.
        if let Ok(prefix) = std::str::from_utf8(&self.pending_utf8[..valid]) {
            self.buffer.push_str(prefix);
        }
        self.pending_utf8.drain(..valid);
        true
    }

    fn parse_available(&mut self) {
        while !self.buffer.is_empty() {
            let leading = self.buffer.len() - self.buffer.trim_start().len();
            self.buffer.drain(..leading);
            if self.buffer.starts_with(',') {
                self.buffer.drain(..1);
                let leading = self.buffer.len() - self.buffer.trim_start().len();
                self.buffer.drain(..leading);
            }
            if self.buffer.starts_with(']') {
                self.buffer.clear();
                break;
            }
            let mut parser = serde_json::Deserializer::from_str(&self.buffer).into_iter::<Value>();
            let Some(Ok(frame)) = parser.next() else {
                break;
            };
            let end = parser.byte_offset();
            let reason = frame
                .get("error")
                .and_then(|_| first_stream_reason(&self.buffer[..end]));
            self.buffer.drain(..end);
            self.progress.objects += 1;
            if let Some(failure) = self.handle_frame(&frame, reason) {
                self.terminal = Some(failure);
                break;
            }
        }
    }

    fn handle_frame(&mut self, frame: &Value, provider_reason: Option<String>) -> Option<Failure> {
        if !frame.is_object() {
            return Some(Failure::new(Kind::ApiError));
        }
        if frame["usageMetadata"].is_object() {
            self.progress.usage = frame["usageMetadata"].clone();
        }
        if let Some(error) = frame.get("error") {
            return Some(self.stream_error(error, provider_reason));
        }
        if truth(&frame["promptFeedback"]["blockReason"]) {
            return Some(Failure::new(Kind::ContentFilter));
        }
        if let Some(candidates) = frame["candidates"].as_array().filter(|v| !v.is_empty()) {
            self.progress.candidates += candidates.len();
            self.handle_candidate(&candidates[0]);
        }
        None
    }

    fn stream_error(&self, error: &Value, provider_reason: Option<String>) -> Failure {
        let status = error["status"]
            .as_str()
            .unwrap_or("API_ERROR")
            .to_uppercase();
        let message = text(&error["message"]);
        if error["code"].as_i64() == Some(503)
            && (status == "UNAVAILABLE" || message.to_lowercase().contains("high demand"))
        {
            let mut failure = Failure::new(Kind::ProviderUnavailable);
            failure.delay_seconds = Some(20.0);
            failure.http_status = Some(503);
            failure.provider_status = (!status.trim().is_empty()).then(|| status.trim().to_owned());
            failure.provider_reason = provider_reason;
            failure.failure_stage = Some("STREAM_ERROR");
            failure.model_id =
                (!self.model.trim().is_empty()).then(|| self.model.trim().to_owned());
            return failure;
        }
        Failure::partial(self.answer.clone(), Some(status))
    }

    fn handle_candidate(&mut self, candidate: &Value) {
        if let Some(parts) = candidate["content"]["parts"].as_array() {
            self.progress.parts += parts.len();
            for part in parts {
                let content = text(&part["text"]);
                if content.is_empty() {
                    continue;
                }
                self.progress.text_parts += 1;
                if part["thought"] == Value::Bool(true) {
                    self.progress.thought_chars += content.chars().count();
                } else {
                    self.collect(content);
                }
            }
        }
        if truth(&candidate["finishReason"]) {
            self.finish_reason = Some(text(&candidate["finishReason"]).to_owned());
        }
    }

    fn collect(&mut self, content: &str) {
        self.answer.push_str(content);
        self.progress.answer_chars += content.chars().count();
        let window = format!("{}{}", self.tseg_tail, content);
        self.progress.tseg_count += window.matches("TSEG_").count();
        let tail = window
            .char_indices()
            .rev()
            .nth(3)
            .map(|(i, _)| i)
            .unwrap_or(0);
        self.tseg_tail = window[tail..].to_owned();
    }

    pub fn progress(&self) -> Value {
        let p = &self.progress;
        json!({
            "frames":p.frames,"bytes":p.bytes,"json_objects":p.objects,"candidates":p.candidates,
            "parts":p.parts,"text_parts":p.text_parts,"answer_chars":p.answer_chars,
            "thought_chars":p.thought_chars,"collected_chars":p.answer_chars,
            "tseg_count":p.tseg_count,"finish_reason":self.finish_reason,
            "usage":if p.usage.is_object(){p.usage.clone()}else{json!({})}
        })
    }

    pub fn finish(self, end: End) -> Response {
        if let Some(failure) = self.terminal {
            return Response::Failed(failure);
        }
        if end != End::Eof {
            return self.interrupted(end);
        }
        if !self.pending_utf8.is_empty() {
            let failure = if self.answer.is_empty() {
                Failure::network(10.0, None)
            } else {
                Failure::partial(self.answer, Some("STREAM_TRUNCATED".into()))
            };
            return Response::Failed(failure);
        }
        let reason = self
            .finish_reason
            .or_else(|| Some("UNKNOWN_INTERRUPT".into()));
        finish_answer(self.answer, reason)
    }

    fn interrupted(self, end: End) -> Response {
        let stalled = end == End::Stalled;
        let failure = if !self.answer.is_empty() {
            Failure::partial(
                self.answer,
                Some(
                    if stalled {
                        "TRANSPORT_STALLED"
                    } else {
                        "NETWORK_ERROR"
                    }
                    .into(),
                ),
            )
        } else if stalled {
            let stage = if self.progress.frames > 0 {
                "FIRST_RESPONSE"
            } else {
                "RESPONSE_HEADERS"
            };
            Failure::network(10.0, Some(stage))
        } else {
            Failure::network(30.0, None)
        };
        Response::Failed(failure)
    }
}
