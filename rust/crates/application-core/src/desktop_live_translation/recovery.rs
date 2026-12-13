//! Import only a fully completed retained result; no Session, key or network access.
use super::{guard, missing};
use crate::{
    chapter_primary::review_primary_coverage,
    database_translation::DatabaseChapterJob,
};
use fuul_storage_core::{
    project_store::{
        fixture_write::{ChapterIdentity, FixtureWriteSession},
        ProjectGlossary,
    },
    Result,
};
use serde_json::Value;
use std::path::Path;

pub struct RecoveryScope<'a> {
    pub key: ChapterIdentity,
    pub review: &'a str,
    pub model: &'a str,
    pub chapter: &'a Value,
}

fn verify_intent(intent: &Value, scope: &RecoveryScope<'_>) -> Result<()> {
    let key = scope.key;
    if intent["status"] != "HOLD_BEFORE_PROVIDER"
        || intent["batch_review"] != scope.review
        || intent["model"] != scope.model
        || intent["account"] != key.account
        || intent["project"] != key.project
        || intent["source"] != key.source
        || intent["chapter"] != key.chapter
        || intent["source_hash"] != scope.chapter["source_hash"]
        || intent["xhtml_sha256"] != scope.chapter["xhtml_sha256"]
    {
        return Err("live recovery intent does not match reviewed batch".into());
    }
    Ok(())
}

fn verify_glossary(
    root: &Path,
    job: &DatabaseChapterJob,
    scope: &RecoveryScope<'_>,
) -> Result<Vec<Value>> {
    let key = scope.key;
    let snapshot = ProjectGlossary::load(
        &root.join("projects.sqlite3"),
        [key.account, key.project, key.source, key.chapter],
    )?;
    if scope.chapter["glossary_sha256"] != snapshot.revision() {
        return Err("project glossary changed before live recovery".into());
    }
    let compiled = job.project_glossary(&snapshot)?;
    let saved = guard::read_optional(&job.workspace().join("glossary_review.json"))?
        .ok_or("missing retained glossary evidence")?;
    if saved != compiled.receipt {
        return Err("retained glossary context differs".into());
    }
    Ok(compiled.rows)
}

fn verify_binding(job: &DatabaseChapterJob, intent: &Value) -> Result<()> {
    if intent["source_hash"] != job.source_hash()
        || intent["xhtml_sha256"] != job.xhtml_hash()
        || intent["database_revision"] != job.revision_binding()
    {
        return Err("source or target changed after original live preparation".into());
    }
    Ok(())
}

/// None means no prior provider fence. A fenced but incomplete result is a HOLD.
pub fn recover_completed(
    root: &Path,
    writer: &FixtureWriteSession,
    scope: RecoveryScope<'_>,
    now: f64,
) -> Result<Option<(DatabaseChapterJob, Value)>> {
    let Some(intent) = guard::read_intent(root, scope.key)? else {
        return Ok(None);
    };
    verify_intent(&intent, &scope)?;
    let workspace = intent["workspace"]
        .as_str()
        .ok_or("missing retained workspace")?;
    let job = DatabaseChapterJob::reopen(writer, scope.key, root, workspace, now)?;
    verify_binding(&job, &intent)?;
    verify_glossary(root, &job, &scope)?;
    let receipt = guard::read_optional(&job.workspace().join("live_outcome.json"))?
        .ok_or("HOLD: no complete retained live response")?;
    job.verify_completed(&receipt)?;
    Ok(Some((job, receipt)))
}

/// Rebuild only the repair plan from retained paid coverage. No key settings,
/// ledger reservation, quality writes or project import.
pub fn review_retained_coverage(
    root: &Path,
    writer: &FixtureWriteSession,
    scope: RecoveryScope<'_>,
    now: f64,
) -> Result<Value> {
    missing_review(root, writer, scope, now, None)
}

/// Explicit offline candidate validation. Never opens a provider session.
pub fn replay_retained_missing(
    root: &Path,
    writer: &FixtureWriteSession,
    scope: RecoveryScope<'_>,
    now: f64,
    reply: &Value,
) -> Result<Value> {
    missing_review(root, writer, scope, now, Some(reply))
}

fn missing_review(
    root: &Path,
    writer: &FixtureWriteSession,
    scope: RecoveryScope<'_>,
    now: f64,
    reply: Option<&Value>,
) -> Result<Value> {
    let intent = guard::read_intent(root, scope.key)?.ok_or("no retained live intent")?;
    verify_intent(&intent, &scope)?;
    let workspace = intent["workspace"]
        .as_str()
        .ok_or("missing retained workspace")?;
    let job = DatabaseChapterJob::reopen_coverage(writer, scope.key, root, workspace, now)?;
    verify_binding(&job, &intent)?;
    let glossary = verify_glossary(root, &job, &scope)?;
    let (job_id, _, _) = job.fixture_identity();
    let input = job.publication_input(&glossary, now);
    let local = input.local;
    let mut plan = review_primary_coverage(
        job.queue(),
        input,
        &job.workspace().join("source.epub"),
        job.chapter(),
        job_id,
    )?;
    let pack = missing::prepare(job.queue(), &plan, local.parent, now)?;
    match (pack, reply) {
        (Some(pack), Some(reply)) => missing::preview(job.queue(), local, &pack, reply, now),
        (Some(pack), None) => {
            plan["strict_missing"] = missing::description(&pack);
            Ok(plan)
        }
        (None, Some(_)) => Err("repair requires a separately reviewed expanded scope".into()),
        (None, None) => {
            plan["strict_missing"] = serde_json::json!({"status":"HOLD"});
            Ok(plan)
        }
    }
}
