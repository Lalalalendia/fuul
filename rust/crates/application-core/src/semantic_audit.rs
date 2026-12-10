//! One admitted bilingual audit of an immutable local translation revision.
//! The caller retains the report until SQLite commit; no hidden provider retry.
use crate::{
    session::KeyLease,
    types::{Error, Execution, Request, Result},
};
use fuul_source_core::quality::semantic;
use fuul_storage_core::quality_store::{AuditSnapshot, QualityStore};
use serde_json::{json, Value};

pub struct AuditRequest<'a> {
    pub request: Request<'a>,
    pub authority: &'a Value,
    pub enabled: bool,
}

pub struct AuditReport {
    snapshot: AuditSnapshot,
    result: Value,
    attempt: Value,
}

impl AuditReport {
    pub fn result(&self) -> &Value {
        &self.result
    }

    pub fn attempt(&self) -> &Value {
        &self.attempt
    }

    /// Keep self if SQLite fails; retry only local persistence.
    pub fn persist(&self, store: &mut QualityStore, now: f64) -> Result<Value> {
        let ids = store
            .persist_audit_if_current(&self.snapshot, &self.result, now)
            .map_err(|_| Error::Storage)?;
        Ok(match ids {
            Some(ids) => {
                json!({"status":"AUDIT_PERSISTED","revision_id":self.snapshot.revision_id(),
                "finding_ids":ids,"audit":self.result,"attempt":self.attempt})
            }
            None => json!({"status":"STALE_REVISION","revision_id":self.snapshot.revision_id()}),
        })
    }
}

pub(crate) trait Sender {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution>;
}

pub(crate) struct Live<'a>(pub(crate) &'a mut (dyn FnMut(Value) + Send));

impl Sender for Live<'_> {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        lease.execute(request, self.0).await
    }
}

impl KeyLease<'_> {
    /// For an independently configured auditor model/key pool, use its own
    /// session lease. Effective model is captured from the actual executor.
    pub async fn audit_revision(
        &self,
        snapshot: AuditSnapshot,
        input: AuditRequest<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Option<AuditReport>> {
        run(self, snapshot, input, &mut Live(observer)).await
    }
}

fn settings(base: &Value, payload: &Value) -> Result<Value> {
    if !base.is_object() {
        return Err(Error::InvalidConfiguration);
    }
    let mut out = base.clone();
    out["prompt"] =
        json!(semantic::build_prompt(payload).map_err(|_| Error::InvalidConfiguration)?);
    out["system_instruction"] = Value::Null;
    out["stream"] = json!(false);
    out["allow_incomplete"] = json!(false);
    out["max_output_tokens"] = json!(4096);
    out["_fuul_model_output_limit"] = json!(false);
    Ok(out)
}

fn response(execution: &Execution, payload: &Value) -> Value {
    let outcome = &execution.attempt.outcome;
    if outcome["status"] != "ok" {
        return semantic::unavailable(
            outcome["kind"].as_str().unwrap_or("PROVIDER_ERROR"),
            "Gemini semantic audit did not return a complete response",
        );
    }
    let raw = outcome["text"].as_str().unwrap_or("");
    semantic::parse_response(raw, payload).unwrap_or_else(|_| {
        semantic::unavailable(
            "InvalidAuditResponse",
            "Gemini audit returned invalid JSON or schema",
        )
    })
}

fn attempt(execution: &Execution) -> Value {
    json!({"model_id":execution.model_id,"http_status":execution.attempt.http_status,
        "status":execution.attempt.outcome["status"],"kind":execution.attempt.outcome["kind"],
        "remaining_before":execution.remaining_before,"remaining_after":execution.remaining_after,
        "key_status_saved":execution.key_status_saved})
}

pub(crate) async fn run(
    lease: &KeyLease<'_>,
    snapshot: AuditSnapshot,
    input: AuditRequest<'_>,
    sender: &mut impl Sender,
) -> Result<Option<AuditReport>> {
    if !input.enabled {
        return Ok(None);
    }
    input.request.allowed()?;
    let translated = snapshot.row()["translated_content"]
        .as_str()
        .ok_or(Error::InvalidConfiguration)?;
    let payload = semantic::build_payload_from_units(
        snapshot.units(),
        translated,
        snapshot.provenance(),
        input.authority,
    )
    .map_err(|_| Error::InvalidConfiguration)?;
    let settings = settings(input.request.settings, &payload)?;
    let execution = sender
        .send(
            lease,
            Request {
                role: "semantic_audit",
                settings: &settings,
                ..input.request
            },
        )
        .await;
    let (mut result, observed, model) = match execution {
        Ok(execution) => {
            if execution.attempt.outcome["kind"] == "CANCEL" {
                return Err(Error::Cancelled);
            }
            (
                response(&execution, &payload),
                attempt(&execution),
                json!(execution.model_id),
            )
        }
        Err(Error::Transport) => (
            semantic::unavailable(
                "Transport",
                "Gemini audit transport did not return a response",
            ),
            json!({"status":"transport_error"}),
            Value::Null,
        ),
        Err(error) => return Err(error),
    };
    result["auditor"] = json!({"provider_id":"gemini","model_id":model});
    Ok(Some(AuditReport {
        snapshot,
        result,
        attempt: observed,
    }))
}

#[cfg(test)]
mod tests;
