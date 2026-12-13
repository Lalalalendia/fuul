//! Bounded recorded-response waves with one ordered database writer.
//! No worker receives the project writer or uses a real provider.
use super::journal::Journal;
use fuul_application_core::{
    database_translation::DatabaseChapterJob,
    desktop_job_wire::{acknowledge, emit},
    Session,
};
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, Result};
use serde_json::{json, Value};
use std::{future::Future, sync::Arc, time::Duration};
use tokio::{sync::Barrier, task::JoinSet};

async fn worker(
    session: Arc<Session>,
    gate: Arc<Barrier>,
    job: Arc<DatabaseChapterJob>,
    fixture: Value,
    now: f64,
) -> Option<Value> {
    let lease = session.lease_key().ok().flatten()?;
    // All workers own distinct leases before any recorded request starts.
    tokio::time::timeout(Duration::from_secs(10), gate.wait())
        .await
        .ok()?;
    job.replay_fixture_with_lease(&fixture, now, &lease)
        .await
        .ok()
}

/// Join every worker, preserving input order even when completion differs.
pub(super) async fn join_wave<F>(workers: impl Iterator<Item = F>) -> (Vec<Option<Value>>, usize)
where
    F: Future<Output = Option<Value>> + Send + 'static,
{
    let mut tasks = JoinSet::new();
    let mut results = Vec::new();
    for (index, task) in workers.enumerate() {
        results.push(None);
        tasks.spawn(async move { (index, task.await) });
    }
    let mut joined = 0;
    while let Some(result) = tasks.join_next().await {
        joined += 1;
        if let Ok((index, receipt)) = result {
            results[index] = receipt;
        }
    }
    (results, joined)
}

async fn wave(
    session: &Arc<Session>,
    jobs: &[Arc<DatabaseChapterJob>],
    fixtures: &[Value],
    now: f64,
) -> (Vec<Option<Value>>, usize) {
    let gate = Arc::new(Barrier::new(jobs.len()));
    let tasks = jobs.iter().zip(fixtures).map(|(job, fixture)| {
        worker(
            session.clone(),
            gate.clone(),
            job.clone(),
            fixture.clone(),
            now,
        )
    });
    join_wave(tasks).await
}

fn commit(
    writer: &mut FixtureWriteSession,
    job: &DatabaseChapterJob,
    fixture: &Value,
    result: &Value,
    journal: &Journal,
) -> Result<Value> {
    journal.begin(fixture)?;
    let receipt = job.commit(writer, result)?;
    journal.saved(fixture, &receipt)?;
    Ok(receipt)
}

pub(super) fn settle(
    writer: &mut FixtureWriteSession,
    jobs: &[Arc<DatabaseChapterJob>],
    fixtures: &[Value],
    results: &[Option<Value>],
    journal: &Journal,
    saved: &mut Vec<Value>,
    total: usize,
    mut verify: impl FnMut(usize) -> Result<()>,
) -> Result<&'static str> {
    for (index, ((job, fixture), result)) in jobs.iter().zip(fixtures).zip(results).enumerate() {
        let Some(result) = result.as_ref().filter(|row| row["status"] == "COMPLETED") else {
            return Ok("BATCH_HELD");
        };
        if !acknowledge("commit", saved.len(), total)? {
            return Ok("BATCH_CANCELLED");
        }
        if verify(index).is_err() {
            return Ok("BATCH_HELD");
        }
        let Ok(receipt) = commit(writer, job, fixture, result, journal) else {
            return Ok("BATCH_HELD");
        };
        saved.push(receipt.clone());
        emit(
            &json!({"event":"chapter_saved","done":saved.len(),"total":total,
            "chapter_index":receipt["chapter_index"],"revision_id":receipt["revision_id"]}),
        )?;
    }
    Ok("BATCH_COMPLETED")
}

pub(super) async fn execute(
    writer: &mut FixtureWriteSession,
    jobs: &[Arc<DatabaseChapterJob>],
    chapters: &[Value],
    workers: usize,
    now: f64,
    journal: &Journal,
    mut saved: Vec<Value>,
) -> Result<Value> {
    let total = chapters.len();
    let remaining = &chapters[saved.len()..];
    let mut status = "BATCH_COMPLETED";
    let mut peak = 0;
    if let Some(first) = jobs.first() {
        let session = Arc::new(first.recorded_session(workers)?);
        for (group, fixtures) in jobs.chunks(workers).zip(remaining.chunks(workers)) {
            if !acknowledge("translate", saved.len(), total)? {
                status = "BATCH_CANCELLED";
                break;
            }
            let (results, joined) = wave(&session, group, fixtures, now).await;
            let completed = results
                .iter()
                .filter(|result| {
                    result
                        .as_ref()
                        .is_some_and(|row| row["status"] == "COMPLETED")
                })
                .count();
            // A completed member passed the all-leases barrier.
            if completed > 0 {
                peak = peak.max(group.len());
            }
            emit(
                &json!({"event":"wave_joined","done":saved.len(),"total":total,
                "workers_joined":joined,"completed":completed}),
            )?;
            status = settle(
                writer,
                group,
                fixtures,
                &results,
                journal,
                &mut saved,
                total,
                |_| Ok(()),
            )?;
            if status != "BATCH_COMPLETED" {
                break;
            }
        }
    }
    Ok(
        json!({"event":"finished","job_kind":"translation_batch","status":status,
        "saved":saved,"done":saved.len(),"total":total,"provider_mode":"replay",
        "peak_leased_workers":peak,"worker_closed":true,"production_authority":false}),
    )
}
