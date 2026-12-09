//! Independent original epub_chunk worker. One provider attempt or one
//! local settlement per call. The manager owns retry/drain decisions.
use super::{attempt, wire, Live, Sender};
use crate::{
    session::KeyLease,
    types::{Error, Request, Result},
};
use fuul_source_core::chapter_pipeline;
use fuul_storage_core::queue::{emergency_source, Finalization, Queue};
use serde_json::{json, Value};

pub struct EmergencyChapter<'a> {
    pub task_id: &'a str,
    pub worker: &'a str,
    pub request: Request<'a>,
    pub custom_prompt: &'a str,
    pub glossary_context: &'a str,
    pub glossary: &'a [Value],
    pub now: f64,
}

impl KeyLease<'_> {
    pub async fn process_emergency_chapter(
        &self,
        queue: &Queue,
        input: EmergencyChapter<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Value> {
        run(self, queue, input, &mut Live(observer)).await
    }
}

pub(super) async fn run(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: EmergencyChapter<'_>,
    sender: &mut impl Sender,
) -> Result<Value> {
    if input.request.cancel.is_cancelled() {
        return Err(Error::Cancelled);
    }
    if !input.now.is_finite() {
        return Err(Error::InvalidConfiguration);
    }
    let Some(owned) = queue
        .finalization_view(input.task_id, input.worker)
        .map_err(|_| Error::Storage)?
    else {
        return Ok(json!({"status":"STALE_OWNER"}));
    };
    let payload = owned.payload();
    if payload[0] != "epub_chunk" {
        return Err(Error::InvalidConfiguration);
    }
    let metadata = &payload[8];
    if !metadata["recovery_checkpoint"].is_null() {
        if metadata["recovery_checkpoint"]["mode"] != "coverage_v2" {
            return Ok(json!({"status":"UNSUPPORTED_CHECKPOINT"}));
        }
        return queue
            .settle_emergency(&owned, input.glossary, input.now)
            .map_err(|_| Error::Storage);
    }
    if !(metadata.is_object() || metadata.is_null())
        || !metadata["partial_translation"].is_null()
        || !owned.debts().is_empty()
    {
        return Ok(json!({"status":"UNSUPPORTED_CHECKPOINT"}));
    }
    send_fresh(lease, queue, input, sender, &owned).await
}

async fn send_fresh(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: EmergencyChapter<'_>,
    sender: &mut impl Sender,
    owned: &Finalization,
) -> Result<Value> {
    let payload = owned.payload();
    input.request.allowed()?;
    let source = emergency_source(payload).map_err(|_| Error::InvalidConfiguration)?;
    let chapter = payload[2].as_str().ok_or(Error::InvalidConfiguration)?;
    let prepared = chapter_pipeline::prepare(&source, chapter, "j0")
        .map_err(|_| Error::InvalidConfiguration)?;
    let atoms = prepared["atoms"]
        .as_array()
        .ok_or(Error::InvalidConfiguration)?;
    if atoms.is_empty() {
        return Ok(json!({"status":"UNSUPPORTED_EMPTY_SOURCE"}));
    }
    // The nested proactive split path for an emergency chunk is not yet
    // wired; do not silently send an oversized legacy fragment.
    if atoms.len() > 80 || !input.request.settings.is_object() {
        return Err(Error::InvalidEnvelope);
    }
    let settings = wire::settings(
        input.request.settings,
        &prepared,
        "j0",
        input.custom_prompt,
        input.glossary_context,
    )?;
    let execution = sender
        .send(
            lease,
            Request {
                settings: &settings,
                role: "translation",
                ..input.request
            },
        )
        .await?;
    let (attempt, coverage) = attempt::decode(&prepared, &execution)?;
    let Some(coverage) = coverage else {
        return Ok(json!({"status":"PROVIDER_STOP","attempt":attempt}));
    };
    let saved = queue
        .save_emergency_response(owned, &coverage)
        .map_err(|_| Error::Storage)?;
    Ok(json!({"status":if saved {"CHUNK_PAID"} else {"STALE_OWNER"},"attempt":attempt}))
}
