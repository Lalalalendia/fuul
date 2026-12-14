//! Serial, individually acknowledged use of the existing glossary worker.
//! No fallback, auto-retry, model substitution or automatic project mutation.
use super::{capture::Prepared, job::Job};
use fuul_application_core::{
    desktop_job_wire::acknowledge, glossary_worker::GlossaryRequest, Request, Session,
};
use fuul_provider_core::{catalog::Catalog, network::Config, transport::Cancellation};
use fuul_source_core::glossary_discovery::source_key;
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, queue::Claim, Result};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

const WORKER: &str = "desktop-glossary";

fn session(root: &Path, plan: &Prepared) -> Result<Session> {
    let (key, settings, ledger) = plan.credentials(root)?;
    let catalog = Catalog::packaged()?;
    Ok(Session::open_from_settings(
        catalog.providers()["gemini"].clone(),
        &json!({"enabled":false}),
        &[key],
        &settings,
        &ledger,
        &plan.selection.model_id,
        Config::new(1, 0.35),
    )?)
}

async fn step(job: &mut Job, plan: &Prepared, session: &Session, claim: &Claim) -> Result<()> {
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

fn terminal(job: &Job, plan: &Prepared, used: usize, ready: bool) -> Result<Value> {
    let mut terms = Vec::new();
    if ready {
        let export = job.queue.export_project_glossary(&plan.id, "supplement")?;
        let known: HashSet<_> = plan
            .initial
            .iter()
            .filter_map(|row| row["original"].as_str())
            .map(source_key)
            .collect();
        let mut seen = HashSet::new();
        for row in export.rows() {
            let key = source_key(row["original"].as_str().ok_or("invalid generated original")?);
            if !known.contains(&key) && seen.insert(key) {
                terms.push(row.clone());
            }
        }
        if terms.len() > 4096 || serde_json::to_vec(&terms)?.len() > 4 * 1024 * 1024 {
            return Err("generated draft exceeds editor budget; retained locally".into());
        }
    }
    Ok(json!({
        "event":"finished","status":if ready {"GLOSSARY_READY"} else {"GLOSSARY_PAUSED"},
        "used":used,"settled":job.settled,"budget":plan.selection.max_requests,
        "job_id":plan.id,"terms":terms,"worker_closed":true,"production_authority":false
    }))
}

async fn execute(root: &Path, plan: &Prepared, mut job: Job) -> Result<Value> {
    let mut provider = None;
    let mut used = 0;
    while let Some(claim) = job.queue.claim(WORKER)? {
        if used >= plan.selection.max_requests {
            return terminal(&job, plan, used, false);
        }
        let phase = match claim.payload[3]["phase"].as_str() {
            Some("discovery") => "glossary_discovery",
            Some("canonization") => "glossary_canonization",
            _ => return Err("invalid glossary queue task".into()),
        };
        if !acknowledge(phase, used, plan.selection.max_requests)? {
            return terminal(&job, plan, used, false);
        }
        if plan.remaining(root)?.is_none() {
            return terminal(&job, plan, used, false);
        }
        if provider.is_none() {
            provider = Some(session(root, plan)?);
        }
        let session = provider.as_ref().ok_or("missing glossary session")?;
        job.begin(&claim.task_id, plan)?;
        step(&mut job, plan, session, &claim).await?;
        used += 1;
    }
    terminal(&job, plan, used, true)
}

pub(super) async fn run(root: &Path, scope: [i64; 3], approved: &Value) -> Result<Value> {
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let writer = FixtureWriteSession::open(root, &timestamp)?;
    if !writer.writes_available() {
        return Err("profile recovery required".into());
    }
    let plan = Prepared::new(root, scope, serde_json::from_value(approved["selection"].clone())?)?;
    if &plan.review() != approved {
        return Err("glossary selection changed after review".into());
    }
    let job = Job::open(root, &plan)?;
    let result = execute(root, &plan, job).await;
    drop(writer);
    result
}
