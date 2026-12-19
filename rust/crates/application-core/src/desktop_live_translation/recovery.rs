//! Import only a fully completed retained result; no Session, key or network access.
use super::{guard, missing};
use crate::{
    chapter_primary::review_primary_coverage,
    database_translation::{ChapterGlossary, DatabaseChapterJob},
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

#[derive(Clone, Copy)]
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
        || (!scope.chapter["database_revision"].is_null()
            && intent["database_revision"] != scope.chapter["database_revision"])
    {
        return Err("live recovery intent does not match reviewed batch".into());
    }
    Ok(())
}

fn verify_glossary(
    root: &Path,
    job: &DatabaseChapterJob,
    scope: &RecoveryScope<'_>,
) -> Result<ChapterGlossary> {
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
    Ok(compiled)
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
    let receipt = match guard::read_optional(&job.workspace().join("repair_outcome.json"))? {
        Some(receipt) => receipt,
        None => guard::read_optional(&job.workspace().join("live_outcome.json"))?
            .ok_or("HOLD: no complete retained live response")?,
    };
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

pub(super) struct PreparedMissing {
    pub(super) job: DatabaseChapterJob,
    pub(super) glossary: ChapterGlossary,
    pub(super) plan: Value,
    pub(super) pack: Option<Value>,
    pub(super) coverage_sha256: String,
}

impl PreparedMissing {
    pub(super) fn description(&self) -> Value {
        if let Some(pack) = &self.pack {
            let mut description = missing::description(pack);
            description["coverage_sha256"] = serde_json::json!(self.coverage_sha256);
            description
        } else {
            serde_json::json!({"status":"HOLD"})
        }
    }

    pub(super) fn require_pack(&self) -> Result<&Value> {
        self.pack
            .as_ref()
            .ok_or_else(|| "repair requires a separately reviewed expanded scope".into())
    }
}

pub(super) fn prepare_missing(
    root: &Path,
    writer: &FixtureWriteSession,
    scope: &RecoveryScope<'_>,
    now: f64,
) -> Result<PreparedMissing> {
    let intent = guard::read_intent(root, scope.key)?.ok_or("no retained live intent")?;
    verify_intent(&intent, scope)?;
    let workspace = intent["workspace"]
        .as_str()
        .ok_or("missing retained workspace")?;
    let job = DatabaseChapterJob::reopen_coverage(writer, scope.key, root, workspace, now)?;
    verify_binding(&job, &intent)?;
    let glossary = verify_glossary(root, &job, scope)?;
    let (job_id, _, _) = job.fixture_identity();
    let input = job.publication_input(&glossary.rows, now);
    let parent = input.local.parent;
    let plan = review_primary_coverage(
        job.queue(),
        input,
        &job.workspace().join("source.epub"),
        job.chapter(),
        job_id,
    )?;
    let pack = missing::prepare(job.queue(), &plan, parent, now)?;
    let coverage_sha256 = missing::checkpoint_hash(job.workspace())?;
    Ok(PreparedMissing {
        job,
        glossary,
        plan,
        pack,
        coverage_sha256,
    })
}

fn missing_review(
    root: &Path,
    writer: &FixtureWriteSession,
    scope: RecoveryScope<'_>,
    now: f64,
    reply: Option<&Value>,
) -> Result<Value> {
    let mut prepared = prepare_missing(root, writer, &scope, now)?;
    if let Some(reply) = reply {
        let local = prepared
            .job
            .publication_input(&prepared.glossary.rows, now)
            .local;
        missing::preview(
            prepared.job.queue(),
            local,
            prepared.require_pack()?,
            reply,
            now,
        )
    } else {
        let description = prepared.description();
        prepared.plan["strict_missing"] = description;
        prepared.plan["repair_attempt_exists"] = serde_json::json!(guard::read_optional(
            &prepared.job.workspace().join("repair_intent.json")
        )?
        .is_some());
        Ok(prepared.plan)
    }
}
