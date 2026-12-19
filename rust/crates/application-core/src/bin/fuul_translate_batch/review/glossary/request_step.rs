//! One provider request, retained response and durable local settlement.
use super::{capture::Prepared, job::Job};
use fuul_application_core::{glossary_worker::GlossaryRequest, Request, Session};
use fuul_provider_core::transport::Cancellation;
use fuul_storage_core::{queue::Claim, Result};
use serde_json::json;
use std::time::{SystemTime, UNIX_EPOCH};

const WORKER: &str = "desktop-glossary";

pub(super) async fn step(
    job: &mut Job,
    plan: &Prepared,
    session: &Session,
    claim: &Claim,
) -> Result<()> {
    let lease = session
        .lease_key_hash(&plan.selection.key_sha256)?
        .ok_or("selected glossary key unavailable")?;
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let request = json!({"stream":false});
    let settings = json!({"glossary_merge_mode":"supplement"});
    let input = GlossaryRequest {
        task: &claim.task_id,
        worker: WORKER,
        request: Request {
            model_id: &plan.selection.model_id,
            settings: &request,
            role: "glossary",
            cancel: &cancel,
            drain: &drain,
        },
        prompt_settings: &settings,
        use_system_instruction: false,
        force_accept: false,
        canonization_batch_size: 50,
        canonization_context: None,
    };
    let report = lease
        .request_glossary(&job.queue, input, &mut |_| {})
        .await?
        .ok_or("glossary task ownership lost")?;
    if report.status() != "GLOSSARY_REPLY_READY" {
        return Err("HOLD: glossary provider reply not accepted".into());
    }
    let retained = report
        .retain(&job.queue)?
        .ok_or("glossary reply ownership lost")?;
    job.retain()?;
    let result = retained.persist(
        &job.queue,
        SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64(),
    )?;
    if !matches!(
        result["status"].as_str(),
        Some("GLOSSARY_DISCOVERY_SETTLED" | "GLOSSARY_CANONIZATION_SETTLED")
    ) {
        return Err("HOLD: glossary reply not settled".into());
    }
    job.settle()
}
