//! Re-evaluate the exact paid reply and register each locally valid chapter.
//! Storage failures propagate without settling the paid queue checkpoint.
use crate::{
    epub_project::{persist_with, BatchPublication, ProjectChapter},
    quality_store::document_id,
    queue::identity::BatchSource,
    Result,
};
use fuul_source_core::{
    epub_batch::{self, BatchGlossary},
    source_snapshot,
};
use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) struct Settled {
    pub successful: Vec<(String, String)>,
    pub failed: Vec<String>,
    pub registered: Vec<Value>,
    pub failures: Vec<Value>,
}

impl Settled {
    fn new() -> Self {
        Self {
            successful: Vec::new(),
            failed: Vec::new(),
            registered: Vec::new(),
            failures: Vec::new(),
        }
    }

    fn fail(&mut self, path: &str, reason: impl ToString) {
        self.failed.push(path.to_owned());
        self.failures
            .push(json!({"path":path,"reason":reason.to_string()}));
    }
}

fn candidates(
    source: &BatchSource,
    raw: &str,
    context: &BatchGlossary<'_>,
) -> Result<(Vec<Value>, Vec<Value>)> {
    let bodies = epub_batch::extract(raw, source.chapters.len())?;
    let prepared = epub_batch::prepare(&source.chapters)?;
    let mut candidates = epub_batch::assess(&prepared, bodies)?;
    context.apply(&prepared, &mut candidates)?;
    epub_batch::restore_documents(&source.chapters, &mut candidates)?;
    Ok((prepared, candidates))
}

fn checked_html(
    source: &str,
    path: &str,
    marked_source: &str,
    candidate: &Value,
) -> Result<String> {
    if candidate["document"]["status"] != "MARKED_CANDIDATE" {
        return Err(format!(
            "batch QA rejected: {}",
            json!({
                "structure":candidate["structure"],"completeness":candidate["completeness"],
                "terminology":candidate["terminology"],"document":candidate["document"]["status"]
            })
        )
        .into());
    }
    let marked = candidate["document"]["html"]
        .as_str()
        .ok_or("missing marked XHTML")?;
    let html = epub_batch::finalize_marked(source, path, marked_source, marked)?;
    // Reject deterministic provenance errors before touching durable output.
    let id = document_id(path, source);
    let snapshot = source_snapshot::snapshot(&id, source, path, "");
    let units = snapshot["source_units"]
        .as_array()
        .ok_or("missing source units")?;
    epub_batch::build_provenance(marked_source, marked, &id, units)?;
    Ok(html)
}

fn persist_one(
    source: &BatchSource,
    index: usize,
    target: &BatchPublication<'_>,
    marked_source: &str,
    candidate: &Value,
    html: &str,
) -> Result<Value> {
    let (path, original) = &source.chapters[index];
    let marked = candidate["document"]["html"]
        .as_str()
        .ok_or("missing marked candidate")?;
    let review = json!({"status":"READY_FOR_REVIEW","chapter_path":path,"epub_path":source.epub,"html":html});
    persist_with(
        ProjectChapter {
            project: target.project,
            output_directory: target.output_directory,
            epub: &source.epub,
            chapter: path,
            suffix: target.suffix,
            provider: target.provider,
            source: original,
            review: &review,
            overwrite: target.overwrite,
            now: target.now,
        },
        |snapshot| {
            epub_batch::build_provenance(
                marked_source,
                marked,
                &snapshot.document_id,
                &snapshot.units,
            )
        },
    )
}

// Different EPUB extensions with the same stem can otherwise overwrite one
// another under the same translation suffix. Windows case-fold conservatively.
fn check_destinations(source: &BatchSource) -> Result<()> {
    let mut seen = HashSet::new();
    for (path, _) in &source.chapters {
        let normalized = path.replace('\\', "/");
        let (stem, _) = normalized.rsplit_once('.').unwrap_or((&normalized, ""));
        if !seen.insert(stem.to_lowercase()) {
            return Err("ambiguous batch output destination".into());
        }
    }
    Ok(())
}

pub(super) fn register(
    source: &BatchSource,
    raw: &str,
    target: &BatchPublication<'_>,
    context: &BatchGlossary<'_>,
) -> Result<Settled> {
    check_destinations(source)?;
    let mut out = Settled::new();
    // Global ambiguous boundary sequences are deterministic provider failures.
    if let Err(reason) = epub_batch::extract(raw, source.chapters.len()) {
        for (path, _) in &source.chapters {
            out.fail(path, &reason);
        }
        return Ok(out);
    }
    let (prepared, candidates) = candidates(source, raw, context)?;
    let mut ready = Vec::new();
    for (index, ((path, original), (prepared, candidate))) in source
        .chapters
        .iter()
        .zip(prepared.iter().zip(&candidates))
        .enumerate()
    {
        let marked_source = prepared["marked_source"]
            .as_str()
            .ok_or("missing marked source")?;
        match checked_html(original, path, marked_source, candidate) {
            Ok(html) => ready.push((index, marked_source, candidate, html)),
            Err(reason) => out.fail(path, reason),
        }
    }
    for (index, marked_source, candidate, html) in ready {
        let path = &source.chapters[index].0;
        let saved = persist_one(source, index, target, marked_source, candidate, &html)?;
        out.successful
            .push((target.completed_ids[index].clone(), path.clone()));
        out.registered.push(json!({"path":path,"result":saved}));
    }
    Ok(out)
}
