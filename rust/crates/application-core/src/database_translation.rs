//! Single selected database chapter -> original EPUB pipeline -> scoped import.
//! A disposable profile owner is required; no production GUI or implicit call.
use crate::{LocalChapter, PrimaryChapter, PublishChapter, Request};
use fuul_source_core::{chapter_context::sha, epub_export, epub_import, publish_text};
use fuul_storage_core::{
    project_store::{
        fixture_write::{ChapterIdentity, FixtureWriteSession, TranslationSource},
        PreparedTranslation,
    },
    quality_store::{AuditSnapshot, QualityStore},
    queue::Queue,
    Result,
};
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
};

const TASK: &str = "chapter";
const WORKER: &str = "database-worker";
const SUFFIX: &str = "_ru.xhtml";
const PROVIDER: &str = "Gemini";

fn escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

/// Byte-exact equivalent of the original Python source_text_to_xhtml.
fn xhtml(title: &str, text: &str) -> String {
    let title = escape(title);
    let body = text
        .replace("\r\n", "\n")
        .replace('\r', "\n")
        .split('\n')
        .map(|line| {
            if line.is_empty() {
                "<p><br/></p>".to_owned()
            } else {
                format!("<p>{}</p>", escape(line))
            }
        })
        .collect::<Vec<_>>()
        .join("\n");
    format!("<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<html xmlns=\"http://www.w3.org/1999/xhtml\">\n<head><title>{title}</title></head>\n<body><h1>{title}</h1>\n{body}</body>\n</html>")
}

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

fn read_local(root: &Path, relative: &str) -> Result<String> {
    let path = root.join(relative);
    let meta = fs::symlink_metadata(&path)?;
    if !meta.is_file() || meta.len() > 2 * 1024 * 1024 || path.canonicalize()? != path {
        return Err("invalid local translation result file".into());
    }
    Ok(fs::read_to_string(path)?)
}

impl DatabaseChapterJob {
    pub fn prepare(writer: &FixtureWriteSession, key: ChapterIdentity, job: &str) -> Result<Self> {
        let source = writer.translation_source(key)?;
        let workspace = writer.create_translation_workspace(job)?;
        let epub = workspace.join("source.epub");
        let relative = format!("chapters/chapter_{:06}.xhtml", key.chapter);
        let chapter = format!("OEBPS/{relative}");
        let content = xhtml(source.title(), source.text());
        let hash = sha(&content);
        epub_export::create(
            &epub,
            &epub_export::Book {
                title: source.title().to_owned(),
                author: "Full Cycle App".into(),
                language: "zh".into(),
                uuid: "00000000-0000-0000-0000-000000000001".into(),
                chapters: vec![epub_export::Chapter {
                    filename: relative,
                    content: content.clone(),
                    title: source.title().to_owned(),
                }],
                resources: Vec::new(),
                cover: None,
            },
        )?;
        if epub_import::read_original_chapter(&epub, &chapter)? != content {
            return Err("database source EPUB readback differs".into());
        }
        let queue = Queue::new()?;
        queue.add(
            TASK,
            &json!(["epub",epub.to_str().ok_or("non-Unicode EPUB path")?,chapter]),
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

    pub fn primary_input<'a>(&'a self, settings: DatabasePrimarySettings<'a>) -> PrimaryChapter<'a> {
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

    fn result_path(&self) -> String {
        format!(
            "translated/{}_ru.xhtml",
            self.chapter.trim_end_matches(".xhtml")
        )
    }

    fn verified_result(&self, receipt: &Value) -> Result<(PreparedTranslation, AuditSnapshot)> {
        if receipt["status"] != "COMPLETED"
            || receipt["quality_status"] != "deterministic_accepted"
            || self.queue.session_work()?["tasks"]["completed"] != 1
        {
            return Err("translation has not completed deterministic acceptance".into());
        }
        let revision = receipt["revision_id"]
            .as_i64()
            .filter(|n| *n > 0)
            .ok_or("missing quality revision")?;
        let relative = self.result_path();
        if receipt["relative_path"] != relative {
            return Err("translation result path differs".into());
        }
        let map: Value = serde_json::from_str(&read_local(&self.workspace, "translation_map.json")?)?;
        if map[self.chapter.as_str()][SUFFIX] != relative {
            return Err("translation map differs".into());
        }
        let html = read_local(&self.workspace, &relative)?;
        let accepted = self.quality_receipt(revision, &html)?;
        let quality = json!({
            "quality_status":"deterministic_accepted","revision_id":revision,
            "document_id":accepted.row()["document_id"],
            "alignment_edges":accepted.provenance().len()
        });
        let (html, _, _) = publish_text::remove_duplicate(&html);
        let text = publish_text::translated_body_text(&html);
        if text.trim().is_empty() {
            return Err("empty accepted body".into());
        }
        let item = PreparedTranslation {
            chapter_index: self.source.identity().chapter,
            html,
            text,
            status: "translated".into(),
            error: String::new(),
            source_hash: self.source.source_hash().into(),
            quality_status: "deterministic_accepted".into(),
            quality,
            revision_id: revision,
        };
        Ok((item, accepted))
    }

    fn quality_receipt(&self, revision: i64, html: &str) -> Result<AuditSnapshot> {
        if !self.workspace.join("translation_quality.sqlite").is_file() {
            return Err("missing quality store".into());
        }
        let store = QualityStore::open(&self.workspace)?;
        let accepted = store
            .audit_snapshot(revision)?
            .ok_or("missing accepted quality revision")?;
        let row = accepted.row();
        if row["original_path"] != self.chapter
            || row["source_content"] != self.xhtml
            || row["source_hash"] != self.xhtml_hash
            || row["translated_content"] != html
            || row["version_suffix"] != SUFFIX
            || row["provider_id"] != PROVIDER
            || row["quality_status"] != "deterministic_accepted"
            || accepted.provenance().is_empty()
            || epub_import::read_original_chapter(&self.epub, &self.chapter)? != self.xhtml
        {
            return Err("accepted translation provenance differs".into());
        }
        Ok(accepted)
    }

    /// Invoke the same primary worker via primary_input/queue; import only a
    /// completed, durable revision. Retain the workspace and queue snapshot.
    pub fn commit(&self, writer: &mut FixtureWriteSession, receipt: &Value) -> Result<Value> {
        let (item, accepted) = self.verified_result(receipt)?;
        self.queue
            .save_for_epub(&self.workspace.join("queue_snapshot.db"), &self.epub)?;
        let revision = writer.commit_translation(&self.source, &item, &accepted)?;
        Ok(json!({"status":"DATABASE_SAVED","chapter_index":item.chapter_index,
            "source_hash":item.source_hash,"revision_id":revision,
            "production_authority":false}))
    }
}
