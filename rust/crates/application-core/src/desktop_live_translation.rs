//! Explicit live Gemini pilot, confined to a disposable profile copy.
//! No fallback to a synthetic response and no automatic second submission.
mod config;
mod guard;
mod recovery;
pub use recovery::{recover_completed, RecoveryScope};

#[cfg(test)]
mod tests;

use crate::{
    database_translation::{DatabaseChapterJob, DatabasePrimarySettings},
    session::{KeyLease, Session},
    types::Request,
};
use config::ConfigFile;
use fuul_provider_core::{network::Config, transport::Cancellation};
use fuul_storage_core::{
    project_store::{fixture_write::ChapterIdentity, ProjectGlossary},
    Result,
};
use serde_json::Value;
use std::{
    collections::BTreeSet,
    path::{Path, PathBuf},
    sync::Arc,
};

pub fn key_review(
    root: &Path,
    key: ChapterIdentity,
    expected: Option<&str>,
) -> Result<Value> {
    config::key_review(root, key, expected)
}

pub struct Plan {
    root: PathBuf,
    key: ChapterIdentity,
    config: ConfigFile,
    glossary_revision: Option<String>,
    batch_review: Option<String>,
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

    pub fn batch_session(plans: &[Arc<Self>], workers: usize) -> Result<Session> {
        let first = plans.first().ok_or("missing live batch plans")?;
        let (settings_path, ledger_path) = config::profile_files(&first.root)?;
        let mut selected = Vec::new();
        let mut seen = BTreeSet::new();
        for plan in plans {
            if plan.root != first.root
                || plan.config.model_id != first.config.model_id
                || plan.config.proxy != first.config.proxy
            {
                return Err("mixed live batch provider settings".into());
            }
            if seen.insert(plan.key_hash()) {
                selected.push(plan.config.selected_key(&settings_path)?);
            }
        }
        Ok(Session::open_from_settings(
            first.config.provider()?,
            &first.config.proxy,
            &selected,
            &settings_path,
            &ledger_path,
            &first.config.model_id,
            Config::new(workers, 0.35),
        )?)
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

    pub async fn execute(&self, job: &DatabaseChapterJob, now: f64) -> Result<Value> {
        self.config.verify_job(job)?;
        self.verify_glossary()?;
        let provider = self.config.provider()?;
        let (settings_path, ledger_path) = config::profile_files(&self.root)?;
        let selected = self.config.selected_key(&settings_path)?;
        let session = Session::open_from_settings(
            provider,
            &self.config.proxy,
            &[selected],
            &settings_path,
            &ledger_path,
            &self.config.model_id,
            Config::new(1, 0.35),
        )?;
        let lease = session.lease_key()?.ok_or("no eligible Gemini key")?;
        self.execute_with_lease(job, now, &lease).await
    }

    pub async fn execute_with_lease(
        &self,
        job: &DatabaseChapterJob,
        now: f64,
        lease: &KeyLease<'_>,
    ) -> Result<Value> {
        self.config.verify_job(job)?;
        self.verify_glossary()?;
        if !lease.matches_key_hash(self.key_hash()) {
            return Err("live worker key differs from approved assignment".into());
        }
        let cancel = Cancellation::default();
        let drain = Cancellation::default();
        let input = job.primary_input(DatabasePrimarySettings {
            request: Request {
                model_id: &self.config.model_id,
                settings: &self.config.request,
                role: "translation",
                cancel: &cancel,
                drain: &drain,
            },
            custom_prompt: &self.config.custom_prompt,
            glossary_context: &self.config.glossary_context,
            glossary: &self.config.glossary,
            now,
        });
        // Persist intent before entering any provider-start path. This guard
        // is not removed even on a local error or a completed response.
        guard::record(
            &self.root,
            self.key,
            job,
            &self.config.model_id,
            self.batch_review.as_deref(),
        )?;
        let result = lease
            .process_primary_chapter(job.queue(), input, &mut |_| {})
            .await;
        job.save_checkpoint()?;
        let result = result?;
        guard::outcome(job.workspace(), &result)?;
        Ok(result)
    }
}
