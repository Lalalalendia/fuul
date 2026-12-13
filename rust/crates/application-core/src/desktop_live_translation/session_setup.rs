//! Open the shared, explicitly selected Gemini session; never a model fallback.
use super::{
    config::{self, ConfigFile},
    plan::Plan,
};
use crate::session::Session;
use fuul_provider_core::network::Config;
use fuul_storage_core::Result;
use std::{collections::BTreeSet, path::Path, sync::Arc};

impl ConfigFile {
    pub(super) fn open_selected(&self, root: &Path) -> Result<Session> {
        let provider = self.provider()?;
        let (settings_path, ledger_path) = config::profile_files(root)?;
        let selected = self.selected_key(&settings_path)?;
        Ok(Session::open_from_settings(
            provider,
            &self.proxy,
            &[selected],
            &settings_path,
            &ledger_path,
            &self.model_id,
            Config::new(1, 0.35),
        )?)
    }
}

impl Plan {
    pub(super) fn open_session(&self) -> Result<Session> {
        self.config.open_selected(&self.root)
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
}
