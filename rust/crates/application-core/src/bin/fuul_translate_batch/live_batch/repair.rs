//! Explicit one-shot live repair and independent local import of its result.
use super::manifest::Manifest;
use crate::journal::Journal;
use fuul_application_core::{
    desktop_job_wire::{acknowledge, emit},
    desktop_live_translation::{
        finish_missing, review_retained_coverage, submit_missing, RecoveryScope, RepairApproval,
    },
};
use fuul_storage_core::{
    project_store::fixture_write::{ChapterIdentity, FixtureWriteSession},
    Result,
};
use serde_json::{json, Value};
use std::{
    io::{self, BufRead, Read},
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

struct Work {
    manifest: Manifest,
    chapters: Vec<Value>,
    saved: Vec<Value>,
    writer: FixtureWriteSession,
    journal: Journal,
    now: f64,
    scope: [i64; 3],
}

impl Work {
    fn open(root: &Path, scope: [i64; 3], digest: &str) -> Result<Self> {
        let manifest = Manifest::load(root, scope, digest)?;
        let time = SystemTime::now();
        let now = time.duration_since(UNIX_EPOCH)?.as_secs_f64();
        let timestamp = chrono::DateTime::<chrono::Utc>::from(time).to_rfc3339();
        let writer = FixtureWriteSession::open(root, &timestamp)?;
        let journal = Journal::new(root, scope, digest);
        let chapters: Vec<Value> =
            serde_json::from_value(serde_json::to_value(&manifest.chapters)?)?;
        let saved = journal.resume(&chapters)?;
        Ok(Self {
            manifest,
            chapters,
            saved,
            writer,
            journal,
            now,
            scope,
        })
    }

    fn next<'a>(&'a self, digest: &'a str) -> Result<RecoveryScope<'a>> {
        let chapter = self
            .chapters
            .get(self.saved.len())
            .ok_or("batch already completed")?;
        let [account, project, source] = self.scope;
        Ok(RecoveryScope {
            key: ChapterIdentity {
                account,
                project,
                source,
                chapter: chapter["chapter_index"]
                    .as_i64()
                    .ok_or("invalid repair chapter")?,
            },
            review: digest,
            model: &self.manifest.model_id,
            chapter,
        })
    }

    fn terminal(&self, status: &str) -> Value {
        json!({"event":"finished","job_kind":"translation_batch","status":status,
            "done":self.saved.len(),"total":self.chapters.len(),"saved":self.saved,
            "worker_closed":true,"production_authority":false,"automatic_retry":false})
    }

    fn local_terminal(&self, status: &str) -> Value {
        let mut result = self.terminal(status);
        result["provider_mode"] = json!("live_recovery");
        result["provider_starts"] = json!(0);
        result["provider_attempts"] = json!(0);
        result
    }
}

fn approval() -> Result<RepairApproval> {
    let mut bytes = Vec::new();
    io::stdin()
        .lock()
        .take(16385)
        .read_until(b'\n', &mut bytes)?;
    if bytes.len() > 16384 || bytes.pop() != Some(b'\n') {
        return Err("missing or oversized repair approval".into());
    }
    Ok(serde_json::from_slice(&bytes)?)
}

pub(crate) async fn repair_events(root: &Path, scope: [i64; 3], digest: &str) -> Result<Value> {
    let approval = approval()?;
    let work = Work::open(root, scope, digest)?;
    let next = work.next(digest)?;
    let config = work.manifest.repair_config(
        &work.manifest.chapters[work.saved.len()],
        &approval.key_sha256,
    )?;
    let preview = review_retained_coverage(root, &work.writer, next, work.now)?;
    approval.validate(&preview["strict_missing"])?;
    if !acknowledge("repair", work.saved.len(), work.chapters.len())? {
        let mut result = work.terminal("BATCH_CANCELLED");
        result["provider_attempts"] = json!(0);
        result["provider_mode"] = json!("live_repair");
        return Ok(result);
    }
    let result = submit_missing(root, &work.writer, next, &approval, config, work.now).await?;
    let mut terminal = work.terminal(result["status"].as_str().ok_or("missing repair status")?);
    terminal["provider_mode"] = json!("live_repair");
    terminal["provider_attempts"] = result["provider_attempts"].clone();
    terminal["repair"] = result;
    Ok(terminal)
}

pub(crate) fn repair_import(root: &Path, scope: [i64; 3], digest: &str) -> Result<Value> {
    let mut work = Work::open(root, scope, digest)?;
    if work.saved.len() == work.chapters.len() {
        return Ok(work.local_terminal("BATCH_COMPLETED"));
    }
    if !acknowledge("commit", work.saved.len(), work.chapters.len())? {
        return Ok(work.local_terminal("BATCH_CANCELLED"));
    }
    let next = work.next(digest)?;
    let (job, result) = finish_missing(
        root,
        &work.writer,
        next,
        &work.manifest.selected_keys,
        work.now,
    )?;
    let chapter = &work.chapters[work.saved.len()];
    work.journal.begin(chapter)?;
    let receipt = job.commit(&mut work.writer, &result)?;
    work.journal.saved(chapter, &receipt)?;
    work.saved.push(receipt.clone());
    emit(
        &json!({"event":"chapter_saved","done":work.saved.len(),"total":work.chapters.len(),
        "chapter_index":receipt["chapter_index"],"revision_id":receipt["revision_id"]}),
    )?;
    Ok(
        work.local_terminal(if work.saved.len() == work.chapters.len() {
            "BATCH_COMPLETED"
        } else {
            "BATCH_RECOVERY_PENDING"
        }),
    )
}
