//! Admitted targeted generation and scoped verification. Caller owns the
//! report until durable local commit, never repeats generation to retry I/O.
use crate::{
    session::KeyLease,
    types::{Error, Execution, Request, Result},
};
use fuul_source_core::{epub_batch::BatchGlossary, quality::repair};
use fuul_storage_core::{
    quality_store::{QualityStore, RepairDraft, RepairVerification},
    queue::{repair_tasks::RepairTaskReply, Finalization, Queue},
};
use serde_json::{json, Value};

mod mapped;

pub struct RepairGeneration {
    draft: RepairDraft,
    result: Value,
    replacements: Option<Value>,
}

impl RepairGeneration {
    pub fn result(&self) -> &Value {
        &self.result
    }
    pub fn persist(
        &self,
        store: &mut QualityStore,
        context: &BatchGlossary<'_>,
        now: f64,
    ) -> Result<Value> {
        match &self.replacements {
            Some(changes) => store
                .save_repair_candidate(&self.draft, changes, context, now)
                .map_err(|_| Error::Storage),
            None => Ok(self.result.clone()),
        }
    }
}

pub struct VerifyReport {
    context: RepairVerification,
    raw: Option<String>,
    error: Option<String>,
    result: Value,
}

impl VerifyReport {
    pub fn result(&self) -> &Value {
        &self.result
    }
    /// Commit only while the original queue claim is still owned.
    pub fn persist_owned(
        &self,
        queue: &Queue,
        expected: &Finalization,
        project: &std::path::Path,
        now: f64,
    ) -> Result<Value> {
        let transient = matches!(
            self.result["attempt"]["kind"].as_str(),
            Some("TEMPORARY_LIMIT" | "NETWORK" | "TRANSPORT_STALLED")
        ) || self.result["attempt"]["status"] == "transport_error";
        queue
            .save_owned_repair_verdict(
                expected,
                project,
                RepairTaskReply {
                    verification: &self.context,
                    raw: self.raw.as_deref(),
                    error: self.error.as_deref(),
                    transient,
                    now,
                },
            )
            .map_err(|_| Error::Storage)
            .map(|result| result.unwrap_or_else(|| json!({"status":"STALE_OWNER"})))
    }

    pub fn persist(&self, store: &mut QualityStore, now: f64) -> Result<Value> {
        store
            .save_repair_verdict(
                &self.context,
                self.raw.as_deref(),
                self.error.as_deref(),
                now,
            )
            .map_err(|_| Error::Storage)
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
    pub async fn generate_targeted_repair(
        &self,
        draft: RepairDraft,
        request: Request<'_>,
        enabled: bool,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Option<RepairGeneration>> {
        generate(self, draft, request, enabled, &mut Live(observer)).await
    }
    pub async fn verify_targeted_repair(
        &self,
        context: RepairVerification,
        request: Request<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<VerifyReport> {
        verify(self, context, request, &mut Live(observer)).await
    }
}

fn settings(base: &Value, prompt: String, tokens: i64) -> Result<Value> {
    if !base.is_object() {
        return Err(Error::InvalidConfiguration);
    }
    let mut out = base.clone();
    out["prompt"] = json!(prompt);
    out["system_instruction"] = Value::Null;
    out["stream"] = json!(false);
    out["allow_incomplete"] = json!(false);
    out["max_output_tokens"] = json!(tokens);
    out["_fuul_model_output_limit"] = json!(false);
    Ok(out)
}

async fn call(
    lease: &KeyLease<'_>,
    request: Request<'_>,
    role: &str,
    prompt: String,
    tokens: i64,
    sender: &mut impl Sender,
) -> Result<(Option<String>, Option<String>, Value)> {
    request.allowed()?;
    let settings = settings(request.settings, prompt, tokens)?;
    match sender
        .send(
            lease,
            Request {
                role,
                settings: &settings,
                ..request
            },
        )
        .await
    {
        Ok(execution) => {
            let outcome = &execution.attempt.outcome;
            if outcome["kind"] == "CANCEL" {
                return Err(Error::Cancelled);
            }
            let raw = if outcome["status"] == "ok" {
                outcome["text"].as_str().map(str::to_owned)
            } else {
                None
            };
            let error = raw
                .is_none()
                .then(|| format!("incomplete provider response: {}", outcome["kind"]));
            let attempt = json!({"model_id":execution.model_id,"http_status":execution.attempt.http_status,
                "remaining_before":execution.remaining_before,"remaining_after":execution.remaining_after,"kind":outcome["kind"]});
            Ok((raw, error, attempt))
        }
        Err(Error::Transport) => Ok((
            None,
            Some("provider transport unavailable".into()),
            json!({"status":"transport_error"}),
        )),
        Err(error) => Err(error),
    }
}

pub(crate) async fn generate(
    lease: &KeyLease<'_>,
    draft: RepairDraft,
    request: Request<'_>,
    enabled: bool,
    sender: &mut impl Sender,
) -> Result<Option<RepairGeneration>> {
    if !enabled {
        return Ok(None);
    }
    let prompt = repair::repair_prompt(draft.plan()).map_err(|_| Error::InvalidConfiguration)?;
    let (raw, error, attempt) =
        call(lease, request, "targeted_repair", prompt, 4096, sender).await?;
    let replacements = raw
        .as_deref()
        .and_then(|text| repair::parse_replacements(text, draft.plan()).ok());
    let result = if replacements.is_some() {
        json!({"status":"REPAIR_GENERATED","attempt":attempt})
    } else {
        json!({"status":"REPAIR_FAILED","error":error.unwrap_or("invalid targeted repair response".into()),"attempt":attempt})
    };
    Ok(Some(RepairGeneration {
        draft,
        result,
        replacements,
    }))
}

async fn verify(
    lease: &KeyLease<'_>,
    context: RepairVerification,
    request: Request<'_>,
    sender: &mut impl Sender,
) -> Result<VerifyReport> {
    if let Some(proof) = context.verified() {
        return Ok(VerifyReport {
            context,
            raw: None,
            error: None,
            result: json!({"status":"VERIFIED_AWAITING_PROMOTION","verification":proof}),
        });
    }
    let prompt =
        repair::verification_prompt(context.payload()).map_err(|_| Error::InvalidConfiguration)?;
    let (raw, error, attempt) = call(lease, request, "repair_verify", prompt, 2048, sender).await?;
    let result = raw
        .as_deref()
        .and_then(|text| repair::parse_verification(text, context.payload()).ok())
        .unwrap_or_else(
            || json!({"completed":false,"status":"pending","error":error,"verdicts":[]}),
        );
    Ok(VerifyReport {
        context,
        raw,
        error,
        result: json!({"verification":result,"attempt":attempt}),
    })
}

pub mod continuation;

#[cfg(test)]
mod tests;
