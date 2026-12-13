//! R2E3a: ordered offline database translation batch, never a live provider.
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
use std::{
    fs,
    path::Path,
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
}

fn read_manifest(root: &Path, scope: [i64; 3]) -> Result<Manifest> {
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
    {
        return Err("invalid batch scope or chapter count".into());
    }
    let mut previous = 0;
    for row in &manifest.chapters {
        let chapter = row["chapter_index"].as_i64().ok_or("missing chapter index")?;
        if chapter <= previous {
            return Err("batch chapters must be unique and ascending".into());
        }
        previous = chapter;
    }
    Ok(manifest)
}

fn prepare_jobs(
    writer: &FixtureWriteSession,
    manifest: &Manifest,
    name: &str,
) -> Result<Vec<DatabaseChapterJob>> {
    let mut jobs = Vec::with_capacity(manifest.chapters.len());
    for (index, row) in manifest.chapters.iter().enumerate() {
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
        jobs.push(job);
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
    job.commit(writer, &result)
}

async fn execute(
    writer: &mut FixtureWriteSession,
    manifest: &Manifest,
    jobs: &[DatabaseChapterJob],
    now: f64,
) -> Result<Value> {
    let total = jobs.len();
    let mut saved = Vec::new();
    let mut status = "BATCH_COMPLETED";
    for (job, fixture) in jobs.iter().zip(&manifest.chapters) {
        let result = process_one(writer, job, fixture, now, saved.len(), total).await;
        match result {
            Ok(receipt) if receipt["status"] == "DATABASE_SAVED" => {
                emit(&json!({"event":"chapter_saved","done":saved.len()+1,"total":total,
                    "chapter_index":receipt["chapter_index"],"revision_id":receipt["revision_id"]}))?;
                saved.push(receipt);
            }
            Ok(receipt) if receipt["status"] == "CANCELLED" => {
                status = "BATCH_CANCELLED";
                break;
            }
            _ => {
                // A failed import may have durable local work. Never retry
                // automatically or claim that a failed chapter was saved.
                status = "BATCH_HELD";
                break;
            }
        }
    }
    Ok(json!({"event":"finished","job_kind":"translation_batch","status":status,
        "saved":saved,"done":saved.len(),"total":total,"provider_mode":"replay",
        "worker_closed":true,"production_authority":false}))
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.len() != 5 || args[0] != "--disposable-batch-replay" {
        return Err("expected explicit offline batch ROOT ACCOUNT PROJECT SOURCE".into());
    }
    let root = Path::new(&args[1]);
    if !root.is_absolute() {
        return Err("absolute disposable profile required".into());
    }
    let root = root.canonicalize()?;
    let mut scope = [0; 3];
    for (target, raw) in scope.iter_mut().zip(&args[2..]) {
        *target = raw.to_str().ok_or("invalid batch identity")?.parse()?;
        if *target <= 0 {
            return Err("invalid batch identity".into());
        }
    }
    let manifest = read_manifest(&root, scope)?;
    let time = SystemTime::now();
    let elapsed = time.duration_since(UNIX_EPOCH)?;
    let timestamp = chrono::DateTime::<chrono::Utc>::from(time).to_rfc3339();
    let name = format!("batch-{}-{}", std::process::id(), elapsed.as_nanos());
    let mut writer = FixtureWriteSession::open(&root, &timestamp)?;
    let jobs = prepare_jobs(&writer, &manifest, &name)?;
    let receipt = execute(&mut writer, &manifest, &jobs, elapsed.as_secs_f64()).await?;
    drop(jobs);
    drop(writer);
    emit(&receipt)
}
