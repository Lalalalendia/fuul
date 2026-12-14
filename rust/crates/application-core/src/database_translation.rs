//! Single selected database chapter -> original EPUB pipeline -> scoped import.
//! A disposable profile owner is required; no production GUI or implicit call.
use crate::{LocalChapter, PrimaryChapter, PublishChapter, Request};
use fuul_storage_core::{
    project_store::fixture_write::{ChapterIdentity, FixtureWriteSession, TranslationSource},
    queue::Queue,
    Result,
};
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
};

mod glossary;
mod result;
pub mod review;
pub use glossary::ChapterGlossary;
mod source_epub;
pub use source_epub::xhtml as database_source_xhtml;

const TASK: &str = "chapter";
const WORKER: &str = "database-worker";
const SUFFIX: &str = "_ru.xhtml";
const PROVIDER: &str = "Gemini";

pub struct DatabasePrimarySettings<'a> {
    pub request: Request<'a>,
    pub custom_prompt: &'a str,
    pub glossary_context: &'a str,
    pub glossary: &'a [Value],
    pub now: f64,
}

pub struct DatabaseChapterJob {
    source: TranslationSource,
    workspace: PathBuf,
    epub: PathBuf,
    chapter: String,
    job: String,
    xhtml: String,
    xhtml_hash: String,
    queue: Queue,
}

fn recovery_file(root: &Path, name: &str, limit: u64) -> Result<PathBuf> {
    let path = root.join(name);
    let meta = fs::symlink_metadata(&path)?;
    if !meta.is_file()
        || meta.file_type().is_symlink()
        || path.canonicalize()? != path
        || meta.len() > limit
    {
        return Err("invalid retained translation file".into());
    }
    Ok(path)
}

impl DatabaseChapterJob {
    pub fn prepare(writer: &FixtureWriteSession, key: ChapterIdentity, job: &str) -> Result<Self> {
        let source = writer.translation_source(key)?;
        let workspace = writer.create_translation_workspace(job)?;
        let epub = workspace.join("source.epub");
        let (chapter, content, hash) = source_epub::create(&source, &epub)?;
        let queue = Queue::new()?;
        queue.add(
            TASK,
            &json!([
                "epub",
                epub.to_str().ok_or("non-Unicode EPUB path")?,
                chapter
            ]),
            0,
            0.0,
        )?;
        if queue.claim(WORKER)?.is_none() {
            return Err("cannot claim selected chapter".into());
        }
        Ok(Self {
            source,
            workspace,
            epub,
            chapter,
            job: job.to_owned(),
            xhtml: content,
            xhtml_hash: hash,
            queue,
        })
    }

    /// Reopen existing local artifacts only. Never creates a provider session.
    pub(crate) fn reopen(
        writer: &FixtureWriteSession,
        key: ChapterIdentity,
        root: &Path,
        name: &str,
        now: f64,
    ) -> Result<Self> {
        let job = Self::reopen_snapshot(writer, key, root, name, now, "queue_snapshot.db")?;
        recovery_file(&job.workspace, "translation_map.json", 2 * 1024 * 1024)?;
        job.require_completed()?;
        Ok(job)
    }

    pub(crate) fn reopen_coverage(
        writer: &FixtureWriteSession,
        key: ChapterIdentity,
        root: &Path,
        name: &str,
        now: f64,
    ) -> Result<Self> {
        let job = Self::reopen_snapshot(writer, key, root, name, now, "primary_coverage.db")?;
        let claim = job.queue.claim(WORKER)?.ok_or("no retained primary task")?;
        if claim.task_id != TASK {
            return Err("retained primary task differs".into());
        }
        Ok(job)
    }

    fn reopen_snapshot(
        writer: &FixtureWriteSession,
        key: ChapterIdentity,
        root: &Path,
        name: &str,
        now: f64,
        snapshot_name: &str,
    ) -> Result<Self> {
        let job = name
            .strip_prefix(".fuul-translation-")
            .filter(|value| !value.is_empty() && value.len() <= 64)
            .ok_or("invalid retained workspace identity")?;
        if !job
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        {
            return Err("invalid retained workspace identity".into());
        }
        let workspace = root.join(name);
        let meta = fs::symlink_metadata(&workspace)?;
        if !meta.is_dir() || meta.file_type().is_symlink() || workspace.canonicalize()? != workspace
        {
            return Err("invalid retained translation workspace".into());
        }
        let source = writer.translation_source(key)?;
        let epub = recovery_file(&workspace, "source.epub", 4 * 1024 * 1024)?;
        let snapshot = recovery_file(&workspace, snapshot_name, 64 * 1024 * 1024)?;
        recovery_file(&workspace, "translation_quality.sqlite", 64 * 1024 * 1024)?;
        let (chapter, xhtml, xhtml_hash) = source_epub::describe(&source);
        let queue = Queue::restore_for_epub(&snapshot, &epub, now)?;
        Ok(Self {
            source,
            workspace,
            epub,
            chapter,
            job: job.to_owned(),
            xhtml,
            xhtml_hash,
            queue,
        })
    }

    pub fn revision_binding(&self) -> Value {
        json!(self.source.revisions())
    }

    pub fn queue(&self) -> &Queue {
        &self.queue
    }

    pub fn workspace(&self) -> &Path {
        &self.workspace
    }

    pub fn chapter(&self) -> &str {
        &self.chapter
    }

    pub fn source_hash(&self) -> &str {
        self.source.source_hash()
    }

    pub fn xhtml_hash(&self) -> &str {
        &self.xhtml_hash
    }

    pub(crate) fn fixture_identity(&self) -> (&str, &str, i64) {
        (&self.job, &self.xhtml_hash, self.source.identity().chapter)
    }

    pub fn project_glossary(
        &self,
        snapshot: &fuul_storage_core::project_store::ProjectGlossary,
    ) -> Result<ChapterGlossary> {
        glossary::compile(snapshot, &self.xhtml, &self.chapter, &self.job)
    }

    pub fn save_checkpoint(&self) -> Result<()> {
        self.queue
            .save_for_epub(&self.workspace.join("queue_snapshot.db"), &self.epub)
    }

    pub(crate) fn publication_input<'a>(
        &'a self,
        glossary: &'a [Value],
        now: f64,
    ) -> PublishChapter<'a> {
        PublishChapter {
            local: LocalChapter {
                parent: TASK,
                worker: WORKER,
                source_hash: &self.xhtml_hash,
                chapter_no: self.source.identity().chapter,
                document: "",
                glossary,
                review_directory: &self.workspace,
            },
            project: &self.workspace,
            output_directory: Path::new("translated"),
            suffix: SUFFIX,
            provider: Some(PROVIDER),
            overwrite: false,
            now,
        }
    }

    pub fn primary_input<'a>(
        &'a self,
        settings: DatabasePrimarySettings<'a>,
    ) -> PrimaryChapter<'a> {
        PrimaryChapter {
            publication: self.publication_input(settings.glossary, settings.now),
            request: settings.request,
            job: &self.job,
            custom_prompt: settings.custom_prompt,
            glossary_context: settings.glossary_context,
        }
    }

    fn require_completed(&self) -> Result<()> {
        if self.queue.session_work()?["tasks"]["completed"] != 1 {
            return Err("translation queue has not completed".into());
        }
        Ok(())
    }

    fn result_scope(&self) -> result::ResultScope<'_> {
        result::ResultScope {
            source: &self.source,
            workspace: &self.workspace,
            epub: &self.epub,
            chapter: &self.chapter,
            xhtml: &self.xhtml,
            xhtml_hash: &self.xhtml_hash,
        }
    }

    pub(crate) fn verify_completed(&self, receipt: &Value) -> Result<()> {
        self.require_completed()?;
        self.result_scope().verified_result(receipt)?;
        Ok(())
    }

    /// Import only a completed, durable revision. Retain the workspace and queue snapshot.
    pub fn commit(&self, writer: &mut FixtureWriteSession, receipt: &Value) -> Result<Value> {
        self.require_completed()?;
        let (item, accepted) = self.result_scope().verified_result(receipt)?;
        self.save_checkpoint()?;
        let revision = writer.commit_translation(&self.source, &item, &accepted)?;
        Ok(
            json!({"status":"DATABASE_SAVED","chapter_index":item.chapter_index,
            "source_hash":item.source_hash,"revision_id":revision,
            "production_authority":false}),
        )
    }
}
