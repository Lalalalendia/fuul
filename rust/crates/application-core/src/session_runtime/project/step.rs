//! Build the actual current task scope and repeat only progress-making
//! processor steps. Never issue a new provider request in local-only mode.
use super::{progress::{released, RunState}, ProjectDriver};
use crate::{
    chapter_finalize::LocalChapter,
    chapter_primary::PrimaryChapter,
    chapter_publish::PublishChapter,
    quota::Quota,
    session_runtime::{snapshot::wall_time, worker::{WorkerContext, WorkerExit}},
    types::{Error, Result},
    worker_dispatch::WorkerStep,
    worker_lifecycle::FailureSettings,
};
use fuul_source_core::{chapter_context::sha, chapter_pipeline, emergency_chunk, epub_import};
use fuul_storage_core::{quality_store::QualityStore, queue::{emergency_source, Finalization}};
use serde_json::{json, Value};
use std::path::Path;

fn child_id(kind: &str, parent: &str, child: &Value) -> String {
    format!("fuul-{kind}:{}", sha(&json!([parent,child]).to_string()))
}

struct Prepared {
    number: i64,
    source: String,
    prompt: String,
    glossary: Vec<Value>,
    children: Vec<String>,
    emergency: Vec<String>,
    split: Option<usize>,
}

impl ProjectDriver {
    fn prepare(&self, owned: &Finalization) -> Result<Prepared> {
        let payload = owned.payload();
        let mut out = Prepared { number: 0, source: String::new(), prompt: String::new(),
            glossary: Vec::new(), children: Vec::new(), emergency: Vec::new(), split: None };
        match payload[0].as_str() {
            Some("epub" | "epub_chunk") => self.prepare_chapter(owned, &mut out)?,
            Some("epub_batch") => {
                let paths = payload[2].as_array().ok_or(Error::InvalidConfiguration)?;
                out.children = paths.iter().map(|path| child_id("batch", owned.parent(), path)).collect();
            }
            _ => {}
        }
        Ok(out)
    }

    fn prepare_chapter(&self, owned: &Finalization, out: &mut Prepared) -> Result<()> {
        let payload = owned.payload();
        if payload[1].as_str() != Some(&self.epub) {
            return Err(Error::InvalidConfiguration);
        }
        let chapter = payload[2].as_str().ok_or(Error::InvalidConfiguration)?;
        out.number = *self.numbers.get(chapter).ok_or(Error::InvalidConfiguration)?;
        out.source = if payload[0] == "epub_chunk" {
            emergency_source(payload).map_err(|_| Error::InvalidConfiguration)?
        } else {
            epub_import::read_original_chapter(Path::new(&self.epub), chapter).map_err(|_| Error::Storage)?
        };
        out.prompt = self.bindings()?.chapter_prompt(chapter, &out.source).map_err(|_| Error::InvalidConfiguration)?;
        out.glossary = self.glossary_rows(chapter)?;
        if payload[0] == "epub" {
            self.split_plan(owned, out)?;
        }
        Ok(())
    }

    fn split_plan(&self, owned: &Finalization, out: &mut Prepared) -> Result<()> {
        if let Some(target) = self.settings.split_soft_target {
            if owned.payload()[3]["recovery_checkpoint"].is_null() {
                let chapter = owned.payload()[2].as_str().ok_or(Error::InvalidConfiguration)?;
                let prepared = chapter_pipeline::prepare(&out.source, chapter, "j0").map_err(|_| Error::InvalidConfiguration)?;
                let atoms = prepared["atoms"].as_array().ok_or(Error::InvalidConfiguration)?;
                out.split = (atoms.len() > target).then_some(target);
            }
        }
        if self.settings.chunk_on_error {
            if let Ok(parts) = emergency_chunk::plan(&out.source) {
                out.emergency = parts.chunks.iter().enumerate()
                    .map(|(index, _)| child_id("chunk", owned.parent(), &json!(index))).collect();
            }
        }
        Ok(())
    }

    fn local_only_allowed(&self, payload: &Value) -> Result<bool> {
        let allowed = match payload[0].as_str() {
            Some("epub") => payload[3]["recovery_checkpoint"]["mode"] == "coverage_v2",
            Some("epub_batch") => payload[3]["recovery_checkpoint"]["mode"] == "batch_html_v1",
            Some("epub_chunk") => payload[8]["recovery_checkpoint"]["mode"] == "coverage_v2",
            Some("repair_verify_task") => {
                let id = payload[1].as_i64().ok_or(Error::InvalidConfiguration)?;
                let store = QualityStore::open(&self.project).map_err(|_| Error::Storage)?;
                let row = store.repair_candidate(id).map_err(|_| Error::Storage)?.ok_or(Error::InvalidConfiguration)?;
                matches!(row["verification_status"].as_str(), Some("accepted" | "rejected" | "review_required"))
                    || store.prepare_repair_verification(id).map_err(|_| Error::Storage)?
                        .and_then(|verification| verification.verified()).is_some()
            }
            _ => false,
        };
        Ok(allowed)
    }

    fn fresh_budget(&self, ctx: &WorkerContext<'_>) -> Result<bool> {
        if !self.settings.fresh_retry || !self.settings.allow_provider {
            return Ok(false);
        }
        let session = ctx.lease.session;
        let model = session.models.select(&session.provider, &self.settings.model_id)?;
        match Quota::new(session.ledger.clone(), &session.provider, &ctx.lease.key,
            session.model(&model)?, "translation").check() {
            Ok(()) => Ok(true),
            Err(Error::Budget { .. }) => Ok(false),
            Err(error) => Err(error),
        }
    }

    async fn step(&self, ctx: &WorkerContext<'_>, owned: &Finalization, warnings: i64) -> Result<Value> {
        if !self.settings.allow_provider && !self.local_only_allowed(owned.payload())? {
            return Ok(json!({"status":"LOCAL_ONLY_BLOCKED"}));
        }
        let prepared = self.prepare(owned)?;
        let settings = &self.settings;
        let context = self.bindings()?;
        let now = wall_time()?;
        let primary = PrimaryChapter {
            publication: PublishChapter {
                local: LocalChapter { parent: owned.parent(), worker: ctx.worker_id, source_hash: "",
                    chapter_no: prepared.number, document: "", glossary: &prepared.glossary,
                    review_directory: &self.project },
                project: &self.project,
                output_directory: &settings.output_directory,
                suffix: &settings.suffix,
                provider: Some(&settings.provider),
                overwrite: settings.overwrite,
                now,
            },
            request: self.request(ctx),
            job: "j0",
            custom_prompt: &settings.custom_prompt,
            glossary_context: &prepared.prompt,
        };
        let input = WorkerStep { primary, epub: &self.epub, context: &context,
            completed_ids: &prepared.children, split: prepared.split.map(|target| (target, "split")) };
        let options = FailureSettings { chunk_on_error: !prepared.emergency.is_empty(),
            fresh_budget_ok: self.fresh_budget(ctx)?, network_warnings: warnings,
            emergency_ids: &prepared.emergency, now };
        ctx.lease.process_worker_step(ctx.queue, input, options, &mut |_| {}).await
    }

    pub(super) async fn run_claim(&self, ctx: &WorkerContext<'_>, task: &str, state: &mut RunState) -> Result<Option<WorkerExit>> {
        while !ctx.control.draining() {
            let owned = ctx.queue.finalization_view(task, ctx.worker_id).map_err(|_| Error::Storage)?
                .ok_or(Error::Storage)?;
            let result = self.step(ctx, &owned, state.warnings).await?;
            if let Some(exit) = state.task_result(ctx, &self.settings, &result).await? {
                return Ok(Some(exit));
            }
            let status = result["status"].as_str().unwrap_or("");
            let after = ctx.queue.finalization_view(task, ctx.worker_id).map_err(|_| Error::Storage)?;
            match after {
                None if released(status) => return Ok(None),
                Some(next) if next != owned && matches!(status, "BATCH_PAID" | "CHUNK_PAID" | "SPLIT_PENDING") => {}
                _ => return Ok(Some(WorkerExit::Blocked)),
            }
        }
        Ok(Some(WorkerExit::Idle))
    }
}
