//! Recorded-only batch execution and manifest admission.
use super::{journal, parallel};
use fuul_application_core::{
    database_translation::DatabaseChapterJob,
    desktop_job_wire::{acknowledge, emit},
};
use fuul_storage_core::{
    project_store::fixture_write::{ChapterIdentity, FixtureWriteSession},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    path::Path,
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};

const MAX_MANIFEST: u64 = 4 * 1024 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    account: i64,
    project: i64,
    source: i64,
    chapters: Vec<Value>,
    #[serde(default = "one_worker")]
    workers: usize,
}

fn one_worker() -> usize {
    1
}

fn read_manifest(root: &Path, scope: [i64; 3]) -> Result<(Manifest, String)> {
    let path = root.join(".fuul-translation-batch.json");
    let meta = fs::symlink_metadata(&path)?;
    if !meta.is_file()
        || meta.file_type().is_symlink()
        || path.canonicalize()? != path
        || meta.len() > MAX_MANIFEST
    {
        return Err("invalid offline batch manifest".into());
    }
    let bytes = fs::read(&path)?;
    if bytes.len() as u64 > MAX_MANIFEST {
        return Err("oversized offline batch manifest".into());
    }
    let manifest: Manifest = serde_json::from_slice(&bytes)?;
    if [manifest.account, manifest.project, manifest.source] != scope
        || manifest.chapters.is_empty()
        || manifest.chapters.len() > 32
        || !(1..=8).contains(&manifest.workers)
    {
        return Err("invalid batch scope or chapter count".into());
    }
    let mut previous = 0;
    for row in &manifest.chapters {
        let chapter = row["chapter_index"]
            .as_i64()
            .ok_or("missing chapter index")?;
        if chapter <= previous {
            return Err("batch chapters must be unique and ascending".into());
        }
        previous = chapter;
    }
    Ok((manifest, format!("{:x}", Sha256::digest(&bytes))))
}

fn prepare_jobs(
    writer: &FixtureWriteSession,
    manifest: &Manifest,
    name: &str,
    skip: usize,
) -> Result<Vec<Arc<DatabaseChapterJob>>> {
    let mut jobs = Vec::with_capacity(manifest.chapters.len() - skip);
    for (index, row) in manifest.chapters.iter().enumerate().skip(skip) {
        let key = ChapterIdentity {
            account: manifest.account,
            project: manifest.project,
            source: manifest.source,
            chapter: row["chapter_index"].as_i64().ok_or("invalid chapter")?,
        };
        let job = DatabaseChapterJob::prepare(writer, key, &format!("{name}-{index}"))?;
        if row["source_hash"] != job.source_hash() || row["xhtml_sha256"] != job.xhtml_hash() {
            return Err("batch recorded response revision mismatch".into());
        }
        job.save_checkpoint()?;
        jobs.push(Arc::new(job));
    }
    Ok(jobs)
}

async fn process_one(
    writer: &mut FixtureWriteSession,
    job: &DatabaseChapterJob,
    fixture: &Value,
    now: f64,
    done: usize,
    total: usize,
    journal: &journal::Journal,
) -> Result<Value> {
    let cancelled = json!({"status":"CANCELLED"});
    if !acknowledge("translate", done, total)? {
        return Ok(cancelled);
    }
    let result = job.replay_fixture(fixture, now).await?;
    if result["status"] != "COMPLETED" {
        return Ok(json!({"status":"TRANSLATION_HELD"}));
    }
    if !acknowledge("commit", done, total)? {
        return Ok(cancelled);
    }
    journal.begin(fixture)?;
    let receipt = job.commit(writer, &result)?;
    journal.saved(fixture, &receipt)?;
    Ok(receipt)
}

async fn execute(
    writer: &mut FixtureWriteSession,
    manifest: &Manifest,
    jobs: &[Arc<DatabaseChapterJob>],
    now: f64,
    journal: &journal::Journal,
    mut saved: Vec<Value>,
) -> Result<Value> {
    let total = manifest.chapters.len();
    let skip = saved.len();
    let mut status = "BATCH_COMPLETED";
    for (job, fixture) in jobs.iter().zip(manifest.chapters.iter().skip(skip)) {
        let result = process_one(writer, job, fixture, now, saved.len(), total, journal).await;
        match result {
            Ok(receipt) if receipt["status"] == "DATABASE_SAVED" => {
                emit(
                    &json!({"event":"chapter_saved","done":saved.len()+1,"total":total,
                    "chapter_index":receipt["chapter_index"],"revision_id":receipt["revision_id"]}),
                )?;
                saved.push(receipt);
            }
            Ok(receipt) if receipt["status"] == "CANCELLED" => {
                status = "BATCH_CANCELLED";
                break;
            }
            _ => {
                // Incomplete commit intent remains on disk; never retry it.
                status = "BATCH_HELD";
                break;
            }
        }
    }
    Ok(
        json!({"event":"finished","job_kind":"translation_batch","status":status,
        "saved":saved,"done":saved.len(),"total":total,"provider_mode":"replay",
        "worker_closed":true,"production_authority":false}),
    )
}

pub(super) async fn run(
    root: &Path,
    scope: [i64; 3],
    resume: bool,
    expected: Option<&str>,
) -> Result<Value> {
    if fuul_storage_core::workspace_profile::is_live(root)? {
        return Err("recorded batch replay cannot target a live profile".into());
    }
    let (manifest, digest) = read_manifest(root, scope)?;
    if expected.is_some_and(|value| value != digest) {
        return Err("reviewed recorded batch manifest changed".into());
    }
    let time = SystemTime::now();
    let elapsed = time.duration_since(UNIX_EPOCH)?;
    let timestamp = chrono::DateTime::<chrono::Utc>::from(time).to_rfc3339();
    let name = format!("batch-{}-{}", std::process::id(), elapsed.as_nanos());
    let mut writer = FixtureWriteSession::open(root, &timestamp)?;
    let journal = journal::Journal::new(root, scope, &digest);
    let saved = if resume {
        journal.resume(&manifest.chapters)?
    } else {
        Vec::new()
    };
    let jobs = prepare_jobs(&writer, &manifest, &name, saved.len())?;
    if !resume {
        journal.start(manifest.chapters.len())?;
    }
    if manifest.workers > 1 {
        return parallel::execute(
            &mut writer,
            &jobs,
            &manifest.chapters,
            manifest.workers,
            elapsed.as_secs_f64(),
            &journal,
            saved,
        )
        .await;
    }
    execute(
        &mut writer,
        &manifest,
        &jobs,
        elapsed.as_secs_f64(),
        &journal,
        saved,
    )
    .await
}
