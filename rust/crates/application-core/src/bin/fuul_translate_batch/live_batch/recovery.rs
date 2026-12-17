//! Local-only recovery of a contiguous verified result prefix.
use super::manifest::Manifest;
use crate::journal::Journal;
use fuul_application_core::{
    desktop_job_wire::{acknowledge, emit},
    desktop_live_translation::{
        recover_completed, replay_retained_missing, review_retained_coverage, RecoveryScope,
    },
};
use fuul_storage_core::{
    project_store::fixture_write::{ChapterIdentity, FixtureWriteSession},
    Result,
};
use serde_json::{json, Value};
use std::{
    io::{self, Read},
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

fn terminal(status: &str, saved: &[Value], total: usize) -> Value {
    json!({"event":"finished","job_kind":"translation_batch","status":status,
        "saved":saved,"done":saved.len(),"total":total,"provider_mode":"live_recovery",
        "worker_closed":true,"production_authority":false,"provider_starts":0})
}

fn recover_prefix(
    root: &Path,
    writer: &mut FixtureWriteSession,
    journal: &Journal,
    scope: [i64; 3],
    manifest: &Manifest,
    digest: &str,
    now: f64,
) -> Result<Value> {
    let chapters = serde_json::to_value(&manifest.chapters)?;
    let chapters = chapters.as_array().ok_or("missing recovery chapters")?;
    let total = chapters.len();
    let mut saved = journal.resume(chapters)?;
    for chapter in chapters.iter().skip(saved.len()) {
        let [account, project, source] = scope;
        let key = ChapterIdentity {
            account,
            project,
            source,
            chapter: chapter["chapter_index"].as_i64().ok_or("invalid chapter")?,
        };
        let recovered = recover_completed(
            root,
            writer,
            RecoveryScope {
                key,
                review: digest,
                model: &manifest.model_id,
                chapter,
            },
            now,
        );
        let (job, result) = match recovered {
            Ok(Some(value)) => value,
            Ok(None) => return Ok(terminal("BATCH_RECOVERY_PENDING", &saved, total)),
            Err(_) => return Ok(terminal("BATCH_HELD", &saved, total)),
        };
        if !acknowledge("commit", saved.len(), total)? {
            return Ok(terminal("BATCH_CANCELLED", &saved, total));
        }
        journal.begin(chapter)?;
        let receipt = job.commit(writer, &result)?;
        journal.saved(chapter, &receipt)?;
        saved.push(receipt.clone());
        emit(
            &json!({"event":"chapter_saved","done":saved.len(),"total":total,
            "chapter_index":receipt["chapter_index"],"revision_id":receipt["revision_id"]}),
        )?;
    }
    Ok(terminal("BATCH_COMPLETED", &saved, total))
}

pub(crate) fn recover(root: &Path, scope: [i64; 3], digest: &str) -> Result<Value> {
    let manifest = Manifest::load(root, scope, digest)?;
    let time = SystemTime::now();
    let elapsed = time.duration_since(UNIX_EPOCH)?;
    let timestamp = chrono::DateTime::<chrono::Utc>::from(time).to_rfc3339();
    let mut writer = FixtureWriteSession::open(root, &timestamp)?;
    let journal = Journal::new(root, scope, digest);
    recover_prefix(
        root,
        &mut writer,
        &journal,
        scope,
        &manifest,
        digest,
        elapsed.as_secs_f64(),
    )
}

/// Report the first unfinished chapter's retained coverage and required repair
/// work; never automatically send or commit that chapter.
pub(crate) fn repair_review(root: &Path, scope: [i64; 3], digest: &str) -> Result<Value> {
    repair(root, scope, digest, None)
}

pub(crate) fn repair_replay(root: &Path, scope: [i64; 3], digest: &str) -> Result<Value> {
    if fuul_storage_core::workspace_profile::is_live(root)? {
        return Err("recorded repair replay cannot target a live profile".into());
    }
    let mut bytes = Vec::new();
    io::stdin().lock().take(262145).read_to_end(&mut bytes)?;
    if bytes.len() > 262144 {
        return Err("oversized offline repair candidate".into());
    }
    let reply: Value = serde_json::from_slice(&bytes)?;
    repair(root, scope, digest, Some(&reply))
}

fn repair(root: &Path, scope: [i64; 3], digest: &str, reply: Option<&Value>) -> Result<Value> {
    let manifest = Manifest::load(root, scope, digest)?;
    let time = SystemTime::now();
    let elapsed = time.duration_since(UNIX_EPOCH)?;
    let timestamp = chrono::DateTime::<chrono::Utc>::from(time).to_rfc3339();
    let writer = FixtureWriteSession::open(root, &timestamp)?;
    let journal = Journal::new(root, scope, digest);
    let chapters = serde_json::to_value(&manifest.chapters)?;
    let chapters = chapters.as_array().ok_or("missing recovery chapters")?;
    let saved = journal.resume(chapters)?;
    let Some(chapter) = chapters.get(saved.len()) else {
        return Ok(terminal("BATCH_COMPLETED", &saved, chapters.len()));
    };
    let [account, project, source] = scope;
    let key = ChapterIdentity {
        account,
        project,
        source,
        chapter: chapter["chapter_index"].as_i64().ok_or("invalid chapter")?,
    };
    let recovery_scope = RecoveryScope {
        key,
        review: digest,
        model: &manifest.model_id,
        chapter,
    };
    let plan = if let Some(reply) = reply {
        replay_retained_missing(root, &writer, recovery_scope, elapsed.as_secs_f64(), reply)?
    } else {
        review_retained_coverage(root, &writer, recovery_scope, elapsed.as_secs_f64())?
    };
    let status = if reply.is_some() {
        "LOCAL_REPAIR_REPLAY"
    } else {
        "LOCAL_REPAIR_REVIEW"
    };
    Ok(json!({
        "event":"finished","job_kind":"translation_batch","status":status,
        "chapter_index":key.chapter,"done":saved.len(),"total":chapters.len(),
        "plan":plan,"provider_starts":0,"production_authority":false,"worker_closed":true
    }))
}
