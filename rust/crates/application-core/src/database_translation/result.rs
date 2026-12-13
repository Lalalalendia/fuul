//! Verify the exact completed, locally registered translation.
use fuul_source_core::{epub_import, publish_text};
use fuul_storage_core::{
    project_store::{fixture_write::TranslationSource, PreparedTranslation},
    quality_store::{AuditSnapshot, QualityStore},
    Result,
};
use serde_json::{json, Value};
use std::{fs, path::Path};

const SUFFIX: &str = "_ru.xhtml";
const PROVIDER: &str = "Gemini";

pub(super) struct ResultScope<'a> {
    pub source: &'a TranslationSource,
    pub workspace: &'a Path,
    pub epub: &'a Path,
    pub chapter: &'a str,
    pub xhtml: &'a str,
    pub xhtml_hash: &'a str,
}

fn read_local(root: &Path, relative: &str) -> Result<String> {
    let path = root.join(relative);
    let meta = fs::symlink_metadata(&path)?;
    if !meta.is_file() || meta.len() > 2 * 1024 * 1024 || path.canonicalize()? != path {
        return Err("invalid local translation result file".into());
    }
    Ok(fs::read_to_string(path)?)
}

impl ResultScope<'_> {
    fn result_path(&self) -> String {
        format!(
            "translated/{}_ru.xhtml",
            self.chapter.trim_end_matches(".xhtml")
        )
    }

    pub(super) fn verified_result(
        &self,
        receipt: &Value,
    ) -> Result<(PreparedTranslation, AuditSnapshot)> {
        if receipt["status"] != "COMPLETED" || receipt["quality_status"] != "deterministic_accepted"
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
        let map: Value =
            serde_json::from_str(&read_local(self.workspace, "translation_map.json")?)?;
        if map[self.chapter][SUFFIX] != relative {
            return Err("translation map differs".into());
        }
        let html = read_local(self.workspace, &relative)?;
        let accepted = self.quality_receipt(revision, &html)?;
        let quality = json!({
            "quality_status":"deterministic_accepted","revision_id":revision,
            "document_id":accepted.row()["document_id"],
            "alignment_edges":accepted.provenance().len()
        });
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
        let store = QualityStore::open(self.workspace)?;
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
            || epub_import::read_original_chapter(self.epub, &self.chapter)? != self.xhtml
        {
            return Err("accepted translation provenance differs".into());
        }
        Ok(accepted)
    }
}
