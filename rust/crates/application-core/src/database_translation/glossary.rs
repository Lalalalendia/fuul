//! Chapter-scoped compilation using the existing canonical body and context pipeline.
use fuul_source_core::{chapter_context::sha, chapter_pipeline, translation_context};
use fuul_storage_core::{project_store::ProjectGlossary, Result};
use serde_json::{json, Value};

pub struct ChapterGlossary {
    pub rows: Vec<Value>,
    pub context: String,
    pub receipt: Value,
}

pub(super) fn compile(
    snapshot: &ProjectGlossary,
    xhtml: &str,
    chapter: &str,
    job: &str,
) -> Result<ChapterGlossary> {
    let prepared = chapter_pipeline::prepare_owned(xhtml, chapter, job)?;
    let nodes = prepared["atoms"]
        .as_array()
        .ok_or("missing canonical source atoms")?
        .iter()
        .map(|atom| -> Result<String> {
            Ok(atom["source_text"]
                .as_str()
                .ok_or("missing atom source")?
                .to_owned())
        })
        .collect::<Result<Vec<_>>>()?;
    let chapters = [chapter.to_owned()];
    let base = translation_context::from_list(snapshot.rows());
    let authority = json!({
        "status":if base.is_empty() && snapshot.versions().is_empty() {"EMPTY_EXPECTED"} else {"READY"},
        "source":"project","entry_count":base.len()
    });
    let compiled = translation_context::compile(
        &translation_context::Scope {
            glossary: &base,
            versions: snapshot.versions(),
            folder: "",
            authority: &authority,
            snapshots: &Value::Null,
            chapter_context_enabled: false,
            chapters: &chapters,
            nodes: &nodes,
            advisory_limit: 0,
        },
        None,
    )?;
    let context = translation_context::format(&compiled)?;
    let rows = translation_context::apply_versioning(&base, snapshot.versions(), &chapters, "")?
        .into_iter()
        .map(|(_, row)| row)
        .collect::<Vec<_>>();
    if context.len() > 200000 || rows.len() > 4096 {
        return Err("oversized chapter glossary context".into());
    }
    let matched = compiled["required"].as_array().map_or(0, Vec::len)
        + compiled["session"].as_array().map_or(0, Vec::len)
        + compiled["advisory"].as_array().map_or(0, Vec::len);
    Ok(ChapterGlossary {
        receipt: json!({
            "revision":snapshot.revision(),"matched":matched,
            "context_sha256":sha(&context),"qc_rows":rows.len()
        }),
        context,
        rows,
    })
}
