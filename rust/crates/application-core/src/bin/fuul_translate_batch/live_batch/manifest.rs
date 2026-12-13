//! Hash-bound live batch selection; no credentials or provider calls.
use fuul_application_core::{
    desktop_key_review::{plan_batch, snapshot_disposable, BatchRequest},
    desktop_live_translation::Plan,
};
use fuul_storage_core::{project_store::fixture_write::ChapterIdentity, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::Read,
    path::Path,
};

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Chapter {
    pub(super) chapter_index: i64,
    source_hash: String,
    xhtml_sha256: String,
    glossary_sha256: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) database_revision: Option<[String; 2]>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Manifest {
    consent: String,
    account: i64,
    project: i64,
    source: i64,
    pub(super) model_id: String,
    pub(super) selected_keys: Vec<String>,
    pub(super) workers: usize,
    request: Value,
    proxy: Value,
    custom_prompt: String,
    pub(super) chapters: Vec<Chapter>,
    #[serde(default)]
    reviewed_waves: Option<Vec<Value>>,
}

#[derive(Deserialize)]
pub(super) struct Assignment {
    chapter_index: i64,
    key_sha256: String,
}

#[derive(Deserialize)]
pub(super) struct Wave {
    pub(super) assignments: Vec<Assignment>,
}

impl Manifest {
    pub(super) fn load(root: &Path, scope: [i64; 3], expected: &str) -> Result<Self> {
        let path = root.join(".fuul-translation-live-batch.json");
        let meta = fs::symlink_metadata(&path)?;
        if !meta.is_file()
            || meta.file_type().is_symlink()
            || path.canonicalize()? != path
            || meta.len() > 1024 * 1024
        {
            return Err("invalid live batch manifest path".into());
        }
        let bytes = fs::read(&path)?;
        if bytes.len() > 1024 * 1024 || format!("{:x}", Sha256::digest(&bytes)) != expected {
            return Err("live batch review changed".into());
        }
        let manifest: Self =
            serde_json::from_slice(&bytes).map_err(|_| "invalid live batch manifest")?;
        if manifest.consent != "SEND_SELECTED_BATCH_TO_GEMINI_ONCE"
            || [manifest.account, manifest.project, manifest.source] != scope
            || !(1..=32).contains(&manifest.chapters.len())
            || !(1..=8).contains(&manifest.workers)
            || manifest.chapters[0].chapter_index <= 0
            || manifest
                .chapters
                .windows(2)
                .any(|pair| pair[0].chapter_index >= pair[1].chapter_index)
        {
            return Err("invalid live batch consent or scope".into());
        }
        Ok(manifest)
    }

    /// Make the exact approved file durable before the first provider boundary.
    pub(super) fn sync_review(root: &Path, expected: &str) -> Result<()> {
        let path = root.join(".fuul-translation-live-batch.json");
        let meta = fs::symlink_metadata(&path)?;
        if !meta.is_file() || meta.file_type().is_symlink() || path.canonicalize()? != path {
            return Err("invalid approved manifest path".into());
        }
        let mut file = fs::OpenOptions::new().read(true).write(true).open(&path)?;
        let mut bytes = Vec::new();
        (&mut file).take(1024 * 1024 + 1).read_to_end(&mut bytes)?;
        if bytes.len() > 1024 * 1024 || format!("{:x}", Sha256::digest(&bytes)) != expected {
            return Err("approved manifest changed before provider boundary".into());
        }
        file.sync_all()?;
        #[cfg(unix)]
        fs::File::open(root)?.sync_all()?;
        Ok(())
    }

    pub(super) fn schedule(&self, root: &Path) -> Result<Vec<Wave>> {
        // Old manifests remain readable for local recovery only, never new sends.
        if self.reviewed_waves.is_none()
            || self.chapters.iter().any(|chapter| {
                chapter.database_revision.as_ref().is_none_or(|rows| {
                    rows.iter().any(|hash| {
                        hash.len() != 64
                            || !hash
                                .bytes()
                                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
                    })
                })
            })
        {
            return Err("live batch requires reviewed database revisions and waves".into());
        }
        let request = BatchRequest {
            model_id: self.model_id.clone(),
            chapters: self.chapters.iter().map(|row| row.chapter_index).collect(),
            selected_keys: self.selected_keys.clone(),
            max_workers: self.workers,
        };
        let plan = plan_batch(&request, &snapshot_disposable(root)?)?;
        if plan["assigned"].as_u64() != Some(self.chapters.len() as u64)
            || plan["excluded"]
                .as_array()
                .is_none_or(|rows| !rows.is_empty())
        {
            return Err("insufficient known local quota for approved batch".into());
        }
        if plan["waves"].as_array() != self.reviewed_waves.as_ref() {
            return Err("reviewed batch key assignment changed".into());
        }
        Ok(serde_json::from_value(plan["waves"].clone())?)
    }

    pub(super) fn chapter_plan(
        &self,
        root: &Path,
        chapter: &Chapter,
        assignment: &Assignment,
        digest: &str,
    ) -> Result<(ChapterIdentity, Plan)> {
        let key = ChapterIdentity {
            account: self.account,
            project: self.project,
            source: self.source,
            chapter: chapter.chapter_index,
        };
        if assignment.chapter_index != key.chapter {
            return Err("live batch assignment order changed".into());
        }
        let value = self.repair_config(chapter, &assignment.key_sha256)?;
        let plan = Plan::from_batch(
            root,
            key,
            value,
            chapter.glossary_sha256.clone(),
            digest.to_owned(),
        )?;
        Ok((key, plan))
    }

    pub(super) fn repair_config(&self, chapter: &Chapter, selected: &str) -> Result<Value> {
        if !self.selected_keys.iter().any(|key| key == selected) {
            return Err("repair key was not in the original reviewed batch".into());
        }
        let key = ChapterIdentity {
            account: self.account,
            project: self.project,
            source: self.source,
            chapter: chapter.chapter_index,
        };
        let value = json!({
            "consent":"SEND_SELECTED_CHAPTER_TO_GEMINI_ONCE",
            "account":key.account,"project":key.project,"source":key.source,"chapter":key.chapter,
            "source_hash":chapter.source_hash,"xhtml_sha256":chapter.xhtml_sha256,
            "model_id":self.model_id,"key_sha256":selected,"request":self.request,
            "proxy":self.proxy,"custom_prompt":self.custom_prompt,"glossary_context":"","glossary":[]
        });
        Ok(value)
    }
}
