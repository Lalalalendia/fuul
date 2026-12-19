//! Immutable reviewed plan and its scoped glossary checks.
use super::{
    config::{self, ConfigFile},
    guard,
};
use crate::database_translation::DatabaseChapterJob;
use fuul_storage_core::{
    project_store::{fixture_write::ChapterIdentity, ProjectGlossary},
    Result,
};
use serde_json::Value;
use std::path::{Path, PathBuf};

pub struct Plan {
    pub(super) root: PathBuf,
    pub(super) key: ChapterIdentity,
    pub(super) config: ConfigFile,
    glossary_revision: Option<String>,
    pub(super) batch_review: Option<String>,
}

impl Plan {
    pub fn load(
        root: &Path,
        key: ChapterIdentity,
        expected: Option<&str>,
        draft: Option<&str>,
    ) -> Result<Self> {
        let root = root.canonicalize()?;
        let mut config = ConfigFile::load(&root, key, expected)?;
        guard::absent(&root, key)?;
        let glossary_revision = if let Some(digest) = draft {
            let revision = config.apply_draft(key, digest)?;
            let (settings, _) = config::profile_files(&root)?;
            config.selected_key(&settings)?;
            revision
        } else {
            None
        };
        Ok(Self {
            root,
            key,
            config,
            glossary_revision,
            batch_review: None,
        })
    }

    /// Same validated single-chapter contract, derived from an approved batch.
    pub fn from_batch(
        root: &Path,
        key: ChapterIdentity,
        value: Value,
        glossary_revision: String,
        batch_review: String,
    ) -> Result<Self> {
        let config = ConfigFile::from_value(value, key)?;
        guard::absent(root, key)?;
        let plan = Self {
            root: root.to_owned(),
            key,
            config,
            glossary_revision: Some(glossary_revision),
            batch_review: Some(batch_review),
        };
        plan.verify_glossary()?;
        Ok(plan)
    }

    pub fn key_hash(&self) -> &str {
        self.config.key_hash()
    }

    fn current_glossary(&self) -> Result<Option<ProjectGlossary>> {
        let Some(expected) = &self.glossary_revision else {
            return Ok(None);
        };
        let key = self.key;
        let snapshot = ProjectGlossary::load(
            &self.root.join("projects.sqlite3"),
            [key.account, key.project, key.source, key.chapter],
        )?;
        if snapshot.revision() != expected.as_str() {
            return Err("project glossary changed after review".into());
        }
        Ok(Some(snapshot))
    }

    pub fn verify_glossary(&self) -> Result<()> {
        self.current_glossary()?;
        Ok(())
    }

    pub fn prepare_glossary(&mut self, job: &DatabaseChapterJob) -> Result<()> {
        if let Some(snapshot) = self.current_glossary()? {
            self.config.verify_job(job)?;
            let compiled = job.project_glossary(&snapshot)?;
            guard::glossary_receipt(job.workspace(), &compiled.receipt)?;
            self.config.glossary = compiled.rows;
            self.config.glossary_context = compiled.context;
        }
        Ok(())
    }
}
