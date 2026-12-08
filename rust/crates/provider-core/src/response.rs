//! Machine-readable Gemini response outcome. Answer content is not a log message.
use serde_json::{json, Value};

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Partial,
    Network,
    ContentFilter,
    Validation,
    ProviderUnavailable,
    ApiError,
}

impl Kind {
    fn name(self) -> &'static str {
        match self {
            Self::Partial => "PARTIAL_GENERATION",
            Self::Network => "NETWORK",
            Self::ContentFilter => "CONTENT_FILTER",
            Self::Validation => "VALIDATION",
            Self::ProviderUnavailable => "PROVIDER_UNAVAILABLE",
            Self::ApiError => "API_ERROR",
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum End {
    Eof,
    Stalled,
    NetworkError,
}

pub struct Failure {
    pub kind: Kind,
    pub partial_text: Option<String>,
    pub reason: Option<String>,
    pub delay_seconds: Option<f64>,
    pub transport_stage: Option<&'static str>,
    pub http_status: Option<u16>,
    pub provider_status: Option<String>,
    pub provider_reason: Option<String>,
    pub failure_stage: Option<&'static str>,
    pub model_id: Option<String>,
}

impl Failure {
    pub fn new(kind: Kind) -> Self {
        Self {
            kind,
            partial_text: None,
            reason: None,
            delay_seconds: None,
            transport_stage: None,
            http_status: None,
            provider_status: None,
            provider_reason: None,
            failure_stage: None,
            model_id: None,
        }
    }

    pub fn partial(text: String, reason: Option<String>) -> Self {
        let mut failure = Self::new(Kind::Partial);
        failure.partial_text = Some(text);
        failure.reason = reason;
        failure.delay_seconds = Some(10.0);
        failure
    }

    pub fn network(delay: f64, stage: Option<&'static str>) -> Self {
        let mut failure = Self::new(Kind::Network);
        failure.delay_seconds = Some(delay);
        failure.transport_stage = stage;
        failure
    }

    pub fn is_network_partial(&self) -> bool {
        self.kind == Kind::Partial
            && matches!(
                self.reason.as_deref().map(str::to_uppercase).as_deref(),
                Some(
                    "NETWORK_ERROR"
                        | "TRANSPORT_STALLED"
                        | "TRANSPORT_TRUNCATED"
                        | "STREAM_TRUNCATED"
                        | "CONNECTION_RESET"
                )
            )
    }

    fn data(&self) -> Value {
        json!({
            "status":"error","kind":self.kind.name(),"partial_text":self.partial_text,
            "reason":self.reason,"delay_seconds":self.delay_seconds,
            "transport_stage":self.transport_stage,"http_status":self.http_status,
            "provider_status":self.provider_status,"provider_reason":self.provider_reason,
            "failure_stage":self.failure_stage,"model_id":self.model_id,
            "network_partial":self.is_network_partial()
        })
    }
}

pub enum Response {
    Complete(String),
    Failed(Failure),
}

impl Response {
    pub fn data(&self) -> Value {
        match self {
            Self::Complete(text) => json!({"status":"ok","text":text}),
            Self::Failed(failure) => failure.data(),
        }
    }
}

pub(crate) fn finish_answer(answer: String, reason: Option<String>) -> Response {
    if reason.as_deref() == Some("STOP") {
        return Response::Complete(answer);
    }
    if !answer.is_empty() {
        return Response::Failed(Failure::partial(answer, reason));
    }
    let kind = if matches!(reason.as_deref(), Some("SAFETY" | "PROHIBITED_CONTENT")) {
        Kind::ContentFilter
    } else {
        Kind::Validation
    };
    Response::Failed(Failure::new(kind))
}
