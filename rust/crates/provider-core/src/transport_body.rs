//! Incremental response consumption. Timeouts are ambiguous availability,
//! never proof of a local connection failure.
use crate::{
    failure, nonstream_response,
    response::{End, Failure, Response},
    stream_response::Decoder,
};
use serde_json::{json, Value};

const MAX_RESPONSE: usize = 64 * 1024 * 1024;
const MAX_ERROR: usize = 1024 * 1024;

enum Payload {
    Stream(Decoder),
    Full(Vec<u8>),
    HttpError(Vec<u8>),
}

pub(crate) struct Body {
    payload: Payload,
    status: u16,
    model: String,
    length: Option<usize>,
    bytes: usize,
    limited: bool,
}

impl Body {
    pub(crate) fn new(status: u16, model: &str, stream: bool, length: Option<u64>) -> Self {
        let payload = if status != 200 {
            Payload::HttpError(Vec::new())
        } else if stream {
            Payload::Stream(Decoder::new(model))
        } else {
            Payload::Full(Vec::new())
        };
        Self {
            payload,
            status,
            model: model.to_owned(),
            length: length.and_then(|n| usize::try_from(n).ok()),
            bytes: 0,
            limited: false,
        }
    }

    /// False means terminal decoder error or bounded-response limit.
    pub(crate) fn push(&mut self, data: &[u8]) -> bool {
        self.bytes = self.bytes.saturating_add(data.len());
        let limit = if self.status == 200 {
            MAX_RESPONSE
        } else {
            MAX_ERROR
        };
        if self.bytes > limit {
            self.limited = true;
            return false;
        }
        match &mut self.payload {
            Payload::Stream(decoder) => decoder.push(data),
            Payload::Full(bytes) | Payload::HttpError(bytes) => {
                bytes.extend_from_slice(data);
                true
            }
        }
    }

    pub(crate) fn progress(&self) -> Value {
        match &self.payload {
            Payload::Stream(decoder) => decoder.progress(),
            _ => json!({"bytes": self.bytes}),
        }
    }

    pub(crate) fn finish(self, end: End) -> Value {
        if self.limited {
            return json!({"status":"error","kind":"PROVIDER_RESPONSE_LIMIT"});
        }
        match self.payload {
            Payload::Stream(decoder) => decoder.finish(end).data(),
            Payload::Full(bytes) => nonstream_response::decode(&bytes, end, self.length).data(),
            Payload::HttpError(bytes) => {
                if end != End::Eof {
                    let failure = if end == End::Stalled {
                        Failure::network(10.0, Some("RESPONSE_BODY"))
                    } else {
                        Failure::network(30.0, None)
                    };
                    return Response::Failed(failure).data();
                }
                let mut data =
                    failure::classify(self.status, &String::from_utf8_lossy(&bytes), &self.model);
                data["status"] = json!("error");
                data
            }
        }
    }
}
