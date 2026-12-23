//! Run reviewed live waves, then settle the database prefix.
use super::manifest::{Manifest, Wave};
use crate::{journal::Journal, parallel};
use fuul_application_core::{
    database_translation::DatabaseChapterJob,
    desktop_job_wire::{acknowledge, emit},
    desktop_live_translation::Plan,
    Session,
};
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, Result};
use serde_json::{json, Value};
use std::{
    path::Path,
    sync::Arc,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tokio::sync::Barrier;

struct Prepared {
    jobs: Vec<Arc<DatabaseChapterJob>>,
    plans: Vec<Arc<Plan>>,
    chapters: Vec<Value>,
    widths: Vec<usize>,
}

fn prepare(
    root: &Path,
    writer: &FixtureWriteSession,
    manifest: &Manifest,
    waves: &[Wave],
    name: &str,
    digest: &str,
) -> Result<Prepared> {
    let mut prepared = Prepared {
        jobs: Vec::new(),
        plans: Vec::new(),
        chapters: Vec::new(),
        widths: waves.iter().map(|wave| wave.assignments.len()).collect(),
    };
    let assignments = waves.iter().flat_map(|wave| &wave.assignments);
    for (index, (chapter, assignment)) in manifest.chapters.iter().zip(assignments).enumerate() {
        let (key, mut plan) = manifest.chapter_plan(root, chapter, assignment, digest)?;
        let job = DatabaseChapterJob::prepare(writer, key, &format!("{name}-{index}"))?;
        if job.revision_binding() != json!(chapter.database_revision) {
            return Err("reviewed source or target database revision changed".into());
        }
        job.save_checkpoint()?;
        plan.prepare_glossary(&job)?;
        prepared.jobs.push(Arc::new(job));
        prepared.plans.push(Arc::new(plan));
        prepared.chapters.push(serde_json::to_value(chapter)?);
    }
    if prepared.jobs.len() != manifest.chapters.len()
        || prepared.widths.iter().sum::<usize>() != prepared.jobs.len()
        || prepared
            .widths
            .iter()
            .any(|width| *width == 0 || *width > manifest.workers)
    {
        return Err("incomplete reviewed batch schedule".into());
    }
    Ok(prepared)
}

async fn worker(
    session: Arc<Session>,
    gate: Arc<Barrier>,
    job: Arc<DatabaseChapterJob>,
    plan: Arc<Plan>,
    now: f64,
) -> Option<Value> {
    let lease = session.lease_key_hash(plan.key_hash()).ok().flatten()?;
    // No requests if any assigned key cannot be leased for this wave.
    tokio::time::timeout(Duration::from_secs(10), gate.wait())
        .await
        .ok()?;
    plan.execute_with_lease(&job, now, &lease).await.ok()
}

fn terminal(status: &str, saved: &[Value], total: usize) -> Value {
    json!({"event":"finished","job_kind":"translation_batch","status":status,
        "saved":saved,"done":saved.len(),"total":total,"provider_mode":"live",
        "worker_closed":true,"production_authority":false,"automatic_retry":false})
}

// Only expose bounded status codes, never provider bodies or request data.
fn wave_outcomes(results: &[Option<Value>]) -> Vec<Value> {
    results
        .iter()
        .map(|result| {
            let Some(result) = result else {
                return json!({"state":"UNCONFIRMED","http_status":null});
            };
            let state = match result["status"].as_str() {
                Some("COMPLETED") => "COMPLETED",
                Some("PROVIDER_STOP") => "PROVIDER_STOP",
                _ => "NOT_COMPLETED",
            };
            let code = result["attempt"]["http_status"]
                .as_u64()
                .filter(|code| (100..=599).contains(code));
            json!({"state":state,"http_status":code})
        })
        .collect()
}

async fn wave(
    session: &Arc<Session>,
    jobs: &[Arc<DatabaseChapterJob>],
    plans: &[Arc<Plan>],
    now: f64,
) -> (Vec<Option<Value>>, usize) {
    let gate = Arc::new(Barrier::new(jobs.len()));
    parallel::join_wave(jobs.iter().zip(plans).map(|(job, plan)| {
        worker(
            session.clone(),
            gate.clone(),
            job.clone(),
            plan.clone(),
            now,
        )
    }))
    .await
}

async fn execute(
    writer: &mut FixtureWriteSession,
    prepared: &Prepared,
    journal: &Journal,
    workers: usize,
    now: f64,
) -> Result<Value> {
    let total = prepared.jobs.len();
    let mut saved = Vec::new();
    if !acknowledge("translate", 0, total)? {
        return Ok(terminal("BATCH_CANCELLED", &saved, total));
    }
    let session = Arc::new(Plan::batch_session(&prepared.plans, workers)?);
    journal.start(total)?;
    let mut offset = 0;
    for &width in &prepared.widths {
        if offset > 0 && !acknowledge("translate", saved.len(), total)? {
            return Ok(terminal("BATCH_CANCELLED", &saved, total));
        }
        let range = offset..offset + width;
        let jobs = &prepared.jobs[range.clone()];
        let plans = &prepared.plans[range.clone()];
        let fixtures = &prepared.chapters[range];
        for plan in plans {
            plan.verify_glossary()?;
        }
        let (results, joined) = wave(&session, jobs, plans, now).await;
        let completed = results
            .iter()
            .filter(|result| {
                result
                    .as_ref()
                    .is_some_and(|row| row["status"] == "COMPLETED")
            })
            .count();
        emit(
            &json!({"event":"wave_joined","done":saved.len(),"total":total,
            "workers_joined":joined,"completed":completed,
            "outcomes":wave_outcomes(&results),"automatic_retry":false}),
        )?;
        let status = parallel::settle(
            writer,
            jobs,
            fixtures,
            &results,
            journal,
            &mut saved,
            total,
            |index| plans[index].verify_glossary(),
        )?;
        if status != "BATCH_COMPLETED" {
            return Ok(terminal(status, &saved, total));
        }
        offset += width;
    }
    Ok(terminal("BATCH_COMPLETED", &saved, total))
}

pub(crate) async fn run(root: &Path, scope: [i64; 3], digest: &str) -> Result<Value> {
    let manifest = Manifest::load(root, scope, digest)?;
    let waves = manifest.schedule(root)?;
    let time = SystemTime::now();
    let elapsed = time.duration_since(UNIX_EPOCH)?;
    let timestamp = chrono::DateTime::<chrono::Utc>::from(time).to_rfc3339();
    let name = format!("live-batch-{}-{}", std::process::id(), elapsed.as_nanos());
    let mut writer = FixtureWriteSession::open(root, &timestamp)?;
    let prepared = prepare(root, &writer, &manifest, &waves, &name, digest)?;
    Manifest::sync_review(root, digest)?;
    let journal = Journal::new(root, scope, digest);
    execute(
        &mut writer,
        &prepared,
        &journal,
        manifest.workers,
        elapsed.as_secs_f64(),
    )
    .await
}

#[cfg(test)]
mod telemetry_tests {
    use super::*;

    #[test]
    fn wave_outcomes_expose_only_confirmed_codes_and_bounded_states() {
        let outcomes = wave_outcomes(&[
            Some(json!({"status":"COMPLETED","attempt":{"http_status":200,"body":"private"}})),
            Some(json!({"status":"PROVIDER_STOP","attempt":{"http_status":429}})),
            Some(json!({"status":"DEFERRED","attempt":{"http_status":999}})),
            None,
        ]);
        assert_eq!(
            outcomes,
            vec![
                json!({"state":"COMPLETED","http_status":200}),
                json!({"state":"PROVIDER_STOP","http_status":429}),
                json!({"state":"NOT_COMPLETED","http_status":null}),
                json!({"state":"UNCONFIRMED","http_status":null}),
            ]
        );
    }
}
