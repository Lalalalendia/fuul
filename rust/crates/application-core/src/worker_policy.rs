//! Pure worker decisions from the original Python ErrorAnalyzer.
//! The caller owns durable failure history, checkpoint writes and queue transitions.
use serde_json::{json, Value};

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Geoblock,
    Quota,
    Auth,
    Temporary,
    Budget,
    Model,
    ProviderUnavailable,
    Network,
    Validation,
    ProviderRequest,
    Invariant,
    Api,
    Cancel,
    Filter,
    Partial,
}

impl Kind {
    fn from_outcome(error: &Value) -> Self {
        match error["kind"].as_str().unwrap_or("") {
            "GEOBLOCK" => Self::Geoblock,
            "QUOTA_EXCEEDED" => Self::Quota,
            "AUTHENTICATION" => Self::Auth,
            "TEMPORARY_LIMIT" => Self::Temporary,
            "REQUEST_BUDGET" => Self::Budget,
            "MODEL_NOT_FOUND" => Self::Model,
            "PROVIDER_UNAVAILABLE" => Self::ProviderUnavailable,
            "NETWORK" | "TRANSPORT_STALLED" => Self::Network,
            "VALIDATION" => Self::Validation,
            "PROVIDER_REQUEST" => Self::ProviderRequest,
            "INTERNAL_INVARIANT" => Self::Invariant,
            "CANCEL" => Self::Cancel,
            "CONTENT_FILTER" => Self::Filter,
            "PARTIAL_GENERATION" if network_partial(error) => Self::Network,
            "PARTIAL_GENERATION" => Self::Partial,
            _ => Self::Api,
        }
    }

    fn name(self) -> &'static str {
        match self {
            Self::Geoblock => "GEOBLOCK",
            Self::Quota => "QUOTA_EXCEEDED",
            Self::Auth => "AUTHENTICATION",
            Self::Temporary => "TEMPORARY_LIMIT",
            Self::Budget => "REQUEST_BUDGET",
            Self::Model => "MODEL_NOT_FOUND",
            Self::ProviderUnavailable => "PROVIDER_UNAVAILABLE",
            Self::Network => "NETWORK",
            Self::Validation => "VALIDATION",
            Self::ProviderRequest => "PROVIDER_REQUEST",
            Self::Invariant => "INTERNAL_INVARIANT",
            Self::Api => "API_ERROR",
            Self::Cancel => "CANCEL",
            Self::Filter => "CONTENT_FILTER",
            Self::Partial => "PARTIAL_GENERATION",
        }
    }

    fn max_attempts(self) -> i64 {
        match self {
            Self::Partial | Self::Validation => 3,
            Self::Filter | Self::Api => 2,
            _ => 1,
        }
    }

    fn allows_chunking(self) -> bool {
        matches!(self, Self::Validation | Self::Api)
    }
}

fn network_partial(error: &Value) -> bool {
    error["network_partial"] == true
        || matches!(
            error["reason"]
                .as_str()
                .unwrap_or("")
                .to_uppercase()
                .as_str(),
            "NETWORK_ERROR"
                | "TRANSPORT_STALLED"
                | "TRANSPORT_TRUNCATED"
                | "STREAM_TRUNCATED"
                | "CONNECTION_RESET"
        )
}

struct Context<'a> {
    error: &'a Value,
    history: &'a Value,
    payload: &'a [Value],
    meta: &'a Value,
    chunk: bool,
    budget_ok: bool,
    warnings: i64,
}

impl<'a> Context<'a> {
    fn new(input: &'a Value) -> Self {
        let payload = input["payload"]
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or(&[]);
        let meta = match payload.first().and_then(Value::as_str) {
            Some("epub") => payload.get(3),
            Some("epub_chunk") => payload.get(8),
            _ => None,
        };
        Self {
            error: &input["error"],
            history: &input["history"],
            payload,
            meta: meta
                .filter(|value| value.is_object())
                .unwrap_or(&Value::Null),
            chunk: input["chunk_on_error"] == true,
            budget_ok: input["fresh_budget_ok"] == true,
            warnings: input["network_warnings"].as_i64().unwrap_or(0),
        }
    }

    fn epub(&self) -> bool {
        self.payload.first().is_some_and(|value| value == "epub")
    }

    fn can_chunk(&self) -> bool {
        self.epub() && self.chunk && self.history["force_chunked"] != true
    }

    fn first_attempt(&self) -> bool {
        self.epub()
            || (self
                .payload
                .first()
                .is_some_and(|value| value == "epub_chunk")
                && self.payload.len() <= 8)
    }

    fn fresh_used(&self) -> bool {
        self.meta["fresh_retry_used"] == true
    }

    fn terminal_checkpoint(&self) -> bool {
        let checkpoint = &self.meta["recovery_checkpoint"];
        match checkpoint["mode"].as_str().unwrap_or("") {
            "split_v2" | "local_repair" | "unit_json_repair" => true,
            "coverage_v2" => checkpoint["deferred_recovery"] == true,
            _ => false,
        }
    }

    fn finalize_only(&self) -> bool {
        let checkpoint = &self.meta["recovery_checkpoint"];
        checkpoint["deferred_recovery"] == true && checkpoint["finalize_only"] == true
    }

    fn terminal(&self, original: Kind) -> bool {
        original == Kind::Validation
            && (self.error["recovery_exhausted"] == true
                || self.terminal_checkpoint()
                || self.error["terminal_debt_results"] == true)
    }

    fn count(&self, kind: Kind) -> i64 {
        self.history["errors"][kind.name()].as_i64().unwrap_or(0)
    }
}

const RETRY: &str = "RETRY_NON_COUNTABLE";
const FAIL: &str = "FAIL_PERMANENTLY";
const CHUNK: &str = "FAIL_AND_ATTEMPT_CHUNK";

struct Decision {
    action: &'static str,
    kind: Kind,
    recorded: Option<Kind>,
    warnings: i64,
    healthy: bool,
    exhausted: bool,
    failover: bool,
}

impl Decision {
    fn new(ctx: &Context<'_>, action: &'static str, kind: Kind) -> Self {
        Self {
            action,
            kind,
            recorded: None,
            warnings: ctx.warnings,
            healthy: false,
            exhausted: false,
            failover: false,
        }
    }

    fn record(mut self, kind: Kind) -> Self {
        if !matches!(kind, Kind::Cancel | Kind::Geoblock | Kind::Model) {
            self.recorded = Some(kind);
        }
        self
    }

    fn healthy(mut self) -> Self {
        self.warnings = 0;
        self.healthy = true;
        self
    }

    fn data(&self) -> Value {
        json!({
            "action":self.action,"kind":self.kind.name(),
            "recorded":self.recorded.map(Kind::name),
            "network_warnings":self.warnings,"healthy":self.healthy,
            "exhausted":self.exhausted,"failover":self.failover
        })
    }
}

/// Evaluate one failure, not a hidden retry loop. Checkpoint and fresh-retry
/// effects must be committed by the queue owner before another provider call.
pub fn decide(input: &Value) -> Value {
    let ctx = Context::new(input);
    let original = Kind::from_outcome(ctx.error);
    if ctx.terminal(original) {
        return terminal(&ctx, original).data();
    }
    if original == Kind::Partial && ctx.error["recovery_checkpoint"]["mode"] == "coverage_v2" {
        return Decision::new(&ctx, RETRY, original).healthy().data();
    }
    let (rule, history) = classify(&ctx, original);
    if let Some(decision) = special(&ctx, rule) {
        return decision.data();
    }
    counted(&ctx, original, rule, history).data()
}

fn terminal(ctx: &Context<'_>, kind: Kind) -> Decision {
    let action = if ctx.finalize_only() {
        if ctx.epub() && !ctx.fresh_used() && ctx.budget_ok {
            "RETRY_FRESH_ONCE"
        } else {
            FAIL
        }
    } else if ctx.can_chunk() {
        CHUNK
    } else {
        FAIL
    };
    Decision::new(ctx, action, kind).record(kind).healthy()
}

fn classify(ctx: &Context<'_>, original: Kind) -> (Kind, Kind) {
    if original != Kind::Partial {
        return (original, original);
    }
    let filtered = matches!(
        ctx.error["reason"]
            .as_str()
            .unwrap_or("")
            .to_uppercase()
            .as_str(),
        "SAFETY" | "PROHIBITED_CONTENT"
    );
    let empty = ctx.error["partial_text"]
        .as_str()
        .unwrap_or("")
        .trim()
        .is_empty()
        && ctx.error["partial_nonempty"] != true;
    if empty && ctx.first_attempt() {
        let kind = if filtered { Kind::Filter } else { Kind::Api };
        (kind, kind)
    } else if filtered {
        (original, Kind::Filter)
    } else {
        (original, original)
    }
}

fn special(ctx: &Context<'_>, kind: Kind) -> Option<Decision> {
    let mut decision = Decision::new(ctx, RETRY, kind);
    match kind {
        Kind::Budget => {
            decision.exhausted = ctx.error["remaining"].as_i64().is_some_and(|n| n <= 0);
        }
        Kind::Geoblock | Kind::Quota | Kind::Auth | Kind::Model | Kind::ProviderRequest => {
            decision.action = "ABORT_WORKER";
        }
        Kind::Temporary | Kind::Cancel => {}
        Kind::Network | Kind::ProviderUnavailable => {
            decision.warnings = decision.warnings.saturating_add(1);
            decision.failover = kind == Kind::ProviderUnavailable;
        }
        Kind::Invariant => {
            decision.action = FAIL;
            decision.recorded = Some(kind);
        }
        _ => return None,
    }
    Some(decision)
}

fn counted(ctx: &Context<'_>, original: Kind, rule: Kind, history: Kind) -> Decision {
    let mut decision = Decision::new(ctx, "RETRY_COUNTABLE", history);
    if matches!(rule, Kind::Validation | Kind::Filter | Kind::Partial) {
        decision = decision.healthy();
    }
    if ctx.fresh_used() {
        if ctx.error["recovery_checkpoint"].is_object() {
            decision.action = RETRY;
            return decision;
        }
        decision.action = FAIL;
        return decision.record(history);
    }
    let total = ctx.history["total_count"].as_i64().unwrap_or(0);
    let count = ctx.count(rule)
        + if rule != history {
            ctx.count(history)
        } else {
            0
        };
    if count.saturating_add(1) >= rule.max_attempts() || total.saturating_add(1) >= 4 {
        decision.action = FAIL;
        if ctx.can_chunk() && chunk_allowed(ctx, history) {
            decision.action = CHUNK;
            decision.kind = original;
        }
    }
    decision.record(history)
}

fn chunk_allowed(ctx: &Context<'_>, history: Kind) -> bool {
    history.allows_chunking()
        || ctx.history["errors"].as_object().is_some_and(|errors| {
            errors.contains_key("VALIDATION") || errors.contains_key("API_ERROR")
        })
}
