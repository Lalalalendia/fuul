//! Explicit live Gemini pilot, confined to a disposable profile copy.
//! No fallback to a synthetic response and no automatic second submission.
#[path = "live/config.rs"]
mod config;
#[path = "live/guard.rs"]
mod guard;

use config::ConfigFile;
use fuul_application_core::{
    database_translation::{DatabaseChapterJob, DatabasePrimarySettings},
    desktop_key_review, Request, Session,
};
use fuul_provider_core::{network::Config, transport::Cancellation};
use fuul_storage_core::{project_store::fixture_write::ChapterIdentity, Result};
use serde_json::Value;
use std::path::{Path, PathBuf};

pub(super) fn key_review(
    root: &Path,
    key: ChapterIdentity,
    expected: Option<&str>,
) -> Result<Value> {
    let root = root.canonicalize()?;
    config::verify_review_root(&root)?;
    ConfigFile::load(&root, key, expected)?;
    let (settings, ledger) = config::profile_files(&root)?;
    let rows = config::read(&settings, 8 * 1024 * 1024)?;
    desktop_key_review::snapshot(&rows, &ledger)
}

pub(super) struct Plan {
    root: PathBuf,
    key: ChapterIdentity,
    config: ConfigFile,
}

impl Plan {
    pub(super) fn load(
        root: &Path,
        key: ChapterIdentity,
        expected: Option<&str>,
        draft: Option<&str>,
    ) -> Result<Self> {
        let root = root.canonicalize()?;
        let mut config = ConfigFile::load(&root, key, expected)?;
        guard::absent(&root, key)?;
        if let Some(digest) = draft {
            config.apply_draft(key, digest)?;
            let (settings, _) = config::profile_files(&root)?;
            config.selected_key(&settings)?;
        }
        Ok(Self { root, key, config })
    }

    pub(super) async fn execute(&self, job: &DatabaseChapterJob, now: f64) -> Result<Value> {
        self.config.verify_job(job)?;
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
        guard::record(&self.root, self.key, job, &self.config.model_id)?;
        let result = lease
            .process_primary_chapter(job.queue(), input, &mut |_| {})
            .await;
        job.save_checkpoint()?;
        let result = result?;
        guard::outcome(job.workspace(), &result)?;
        Ok(result)
    }
}
