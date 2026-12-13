//! Single selected database chapter -> original EPUB pipeline -> scoped import.
//! A disposable profile owner is required; no production GUI or implicit call.
use crate::{LocalChapter, PrimaryChapter, PublishChapter, Request};
use fuul_storage_core::{
    project_store::fixture_write::{ChapterIdentity, FixtureWriteSession, TranslationSource},
    queue::Queue,
    Result,
};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

mod glossary;
mod result;
pub use glossary::ChapterGlossary;
mod source_epub;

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

    pub fn primary_input<'a>(
        &'a self,
        settings: DatabasePrimarySettings<'a>,
    ) -> PrimaryChapter<'a> {
        PrimaryChapter {
            publication: PublishChapter {
                local: LocalChapter {
                    parent: TASK,
                    worker: WORKER,
                    source_hash: &self.xhtml_hash,
                    chapter_no: self.source.identity().chapter,
                    document: "",
                    glossary: settings.glossary,
                    review_directory: &self.workspace,
                },
                project: &self.workspace,
                output_directory: Path::new("translated"),
                suffix: SUFFIX,
                provider: Some(PROVIDER),
                overwrite: false,
                now: settings.now,
            },
            request: settings.request,
            job: &self.job,
            custom_prompt: settings.custom_prompt,
            glossary_context: settings.glossary_context,
        }
    }

    /// Invoke the same primary worker via primary_input/queue; import only a
    /// completed, durable revision. Retain the workspace and queue snapshot.
    pub fn commit(&self, writer: &mut FixtureWriteSession, receipt: &Value) -> Result<Value> {
        if self.queue.session_work()?["tasks"]["completed"] != 1 {
            return Err("translation queue has not completed".into());
        }
        let scope = result::ResultScope {
            source: &self.source,
            workspace: &self.workspace,
            epub: &self.epub,
            chapter: &self.chapter,
            xhtml: &self.xhtml,
            xhtml_hash: &self.xhtml_hash,
        };
        let (item, accepted) = scope.verified_result(receipt)?;
        self.save_checkpoint()?;
        let revision = writer.commit_translation(&self.source, &item, &accepted)?;
        Ok(
            json!({"status":"DATABASE_SAVED","chapter_index":item.chapter_index,
            "source_hash":item.source_hash,"revision_id":revision,
            "production_authority":false}),
        )
    }
}
