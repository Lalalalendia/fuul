//! One admitted HTML batch attempt, or local extraction of an owned paid reply.
//! Candidates are NOT accepted translations; publication and queue partition
//! are deliberately left to the per-chapter validator.
use super::{attempt, BatchChapter, Live, Sender};
use crate::{
    session::KeyLease,
    types::{Error, Request, Result},
};
use fuul_source_core::epub_batch::{self, BatchGlossary};
use fuul_storage_core::queue::{BatchSource, Finalization, Queue};
use serde_json::{json, Value};

impl KeyLease<'_> {
    pub async fn process_batch_chapters(
        &self,
        queue: &Queue,
        input: BatchChapter<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Value> {
        run(self, queue, input, &mut Live(observer)).await
    }

    /// Use the actual project glossary, version map and chapter memory for
    /// both the provider prompt and local evaluation of a retained reply.
    pub async fn process_batch_chapters_scoped(
        &self,
        queue: &Queue,
        input: BatchChapter<'_>,
        context: &BatchGlossary<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Value> {
        run_scoped(self, queue, input, Some(context), &mut Live(observer)).await
    }
}

pub(super) async fn run(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: BatchChapter<'_>,
    sender: &mut impl Sender,
) -> Result<Value> {
    run_scoped(lease, queue, input, None, sender).await
}

pub(super) async fn run_scoped(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: BatchChapter<'_>,
    context: Option<&BatchGlossary<'_>>,
    sender: &mut impl Sender,
) -> Result<Value> {
    if input.request.cancel.is_cancelled() {
        return Err(Error::Cancelled);
    }
    let Some(owned) = queue
        .finalization_view(input.task_id, input.worker)
        .map_err(|_| Error::Storage)?
    else {
        return Ok(json!({"status":"STALE_OWNER"}));
    };
    let payload = owned.payload();
    if payload[0] != "epub_batch" || !owned.debts().is_empty() {
        return Err(Error::InvalidConfiguration);
    }
    let metadata = &payload[3];
    let checkpoint = &metadata["recovery_checkpoint"];
    let source = BatchSource::load(payload).map_err(|_| Error::InvalidConfiguration)?;
    if !checkpoint.is_null() {
        return resume(queue, &owned, &source, input.worker, context);
    }
    if !(metadata.is_null() || metadata.is_object()) || !metadata["partial_translation"].is_null() {
        return Ok(json!({"status":"UNSUPPORTED_CHECKPOINT"}));
    }
    send_fresh(lease, queue, input, sender, &owned, &source, context).await
}

fn resume(
    queue: &Queue,
    owned: &Finalization,
    source: &BatchSource,
    worker: &str,
    context: Option<&BatchGlossary<'_>>,
) -> Result<Value> {
    let checkpoint = &owned.payload()[3]["recovery_checkpoint"];
    if checkpoint["mode"] != "batch_html_v1" {
        return Ok(json!({"status":"UNSUPPORTED_CHECKPOINT"}));
    }
    if checkpoint["source_hashes"] != source.hashes() {
        return Err(Error::InvalidConfiguration);
    }
    let raw = checkpoint["raw_response"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or(Error::InvalidConfiguration)?;
    let extracted = epub_batch::extract(raw, source.chapters.len());
    if queue
        .finalization_view(owned.parent(), worker)
        .map_err(|_| Error::Storage)?
        .as_ref()
        != Some(owned)
    {
        return Ok(json!({"status":"STALE_OWNER"}));
    }
    match extracted {
        Ok(bodies) => {
            let prepared =
                epub_batch::prepare(&source.chapters).map_err(|_| Error::InvalidConfiguration)?;
            let mut chapters =
                epub_batch::assess(&prepared, bodies).map_err(|_| Error::InvalidConfiguration)?;
            if let Some(context) = context {
                context
                    .apply(&prepared, &mut chapters)
                    .map_err(|_| Error::InvalidConfiguration)?;
            } else {
                for chapter in &mut chapters {
                    chapter["terminology"] = json!({"status":"NOT_CHECKED_NO_CONTEXT"});
                }
            }
            epub_batch::restore_documents(&source.chapters, &mut chapters)
                .map_err(|_| Error::InvalidConfiguration)?;
            if queue
                .finalization_view(owned.parent(), worker)
                .map_err(|_| Error::Storage)?
                .as_ref()
                != Some(owned)
            {
                return Ok(json!({"status":"STALE_OWNER"}));
            }
            Ok(
                json!({"status":"BATCH_CANDIDATES","chapters":chapters,"attempt":checkpoint["attempt"]}),
            )
        }
        Err(error) => Ok(
            json!({"status":"BATCH_BOUNDARIES_INVALID","reason":error.to_string(),"attempt":checkpoint["attempt"]}),
        ),
    }
}

async fn send_fresh(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: BatchChapter<'_>,
    sender: &mut impl Sender,
    owned: &Finalization,
    source: &BatchSource,
    context: Option<&BatchGlossary<'_>>,
) -> Result<Value> {
    input.request.allowed()?;
    let settings = settings(&input, source, context)?;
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
    let summary = attempt::summary(&execution);
    let outcome = &execution.attempt.outcome;
    let raw = if outcome["status"] == "ok" {
        outcome["text"].as_str()
    } else if outcome["kind"] == "PARTIAL_GENERATION" {
        outcome["partial_text"].as_str()
    } else {
        None
    };
    let Some(raw) = raw.filter(|text| !text.trim().is_empty()) else {
        return Ok(json!({"status":"PROVIDER_STOP","attempt":summary}));
    };
    let saved = queue
        .save_batch_attempt(owned, source, raw, &summary)
        .map_err(|_| Error::Storage)?;
    Ok(json!({"status":if saved {"BATCH_PAID"} else {"STALE_OWNER"},"attempt":summary}))
}

fn settings(
    input: &BatchChapter<'_>,
    source: &BatchSource,
    context: Option<&BatchGlossary<'_>>,
) -> Result<Value> {
    if !input.request.settings.is_object() {
        return Err(Error::InvalidConfiguration);
    }
    let prepared =
        epub_batch::prepare(&source.chapters).map_err(|_| Error::InvalidConfiguration)?;
    let combined = epub_batch::combined(&prepared).map_err(|_| Error::InvalidConfiguration)?;
    let glossary = match context {
        Some(context) => context
            .prompt(&source.chapters)
            .map_err(|_| Error::InvalidConfiguration)?,
        None => input.glossary_context.to_owned(),
    };
    let prompt = epub_batch::build_prompt(&combined, input.custom_prompt, &glossary)
        .map_err(|_| Error::InvalidConfiguration)?;
    if !prompt.contains(&combined) {
        return Err(Error::InvalidConfiguration);
    }
    let mut settings = input.request.settings.clone();
    settings["prompt"] = json!(prompt);
    settings["allow_incomplete"] = json!(settings["stream"].as_bool().unwrap_or(false));
    Ok(settings)
}
