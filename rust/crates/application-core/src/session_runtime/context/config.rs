//! Explicit preflight settings, isolated from translation and glossary workers.
use crate::{
    types::{Error, Request, Result},
};
use super::super::{snapshot::RuntimeConfig, worker::WorkerContext};
use fuul_storage_core::queue::{context_tasks::ContextRules, Queue};
use serde_json::Value;
use std::{path::PathBuf, time::Duration};

pub struct ContextSettings {
    pub model_id: String,
    pub request: Value,
    pub glossary: Vec<(String, Value)>,
    pub versions: Vec<(String, Value)>,
    pub authority: Value,
    pub advisory_limit: i64,
    pub allow_provider: bool,
    pub retry_delay: Duration,
    pub max_transient_retries: u32,
}

pub(in crate::session_runtime) struct ContextDriver {
    pub(super) settings: ContextSettings,
    project: PathBuf,
    epub: PathBuf,
}

impl ContextDriver {
    pub(in crate::session_runtime) fn new(
        config: &RuntimeConfig,
        settings: ContextSettings,
        queue: &Queue,
    ) -> Result<Self> {
        if config.continue_repairs
            || settings.model_id.is_empty()
            || !settings.request.is_object()
            || !matches!(
                settings.authority["status"].as_str(),
                Some("READY" | "READY_WITH_WARNINGS" | "EMPTY_EXPECTED")
            )
            || settings.retry_delay.is_zero()
            || settings.retry_delay > Duration::from_secs(3600)
            || settings.max_transient_retries == 0
        {
            return Err(Error::InvalidConfiguration);
        }
        let driver = Self {
            settings,
            project: config.project.clone(),
            epub: config.epub.clone(),
        };
        let scope = driver.rules().scope().map_err(|_| Error::Storage)?;
        queue
            .bind_context_session(
                config.epub.to_str().ok_or(Error::InvalidConfiguration)?,
                &scope,
            )
            .map_err(|_| Error::InvalidConfiguration)?;
        Ok(driver)
    }

    pub(super) fn rules(&self) -> ContextRules<'_> {
        ContextRules {
            project: &self.project,
            epub: &self.epub,
            glossary: &self.settings.glossary,
            versions: &self.settings.versions,
            authority: &self.settings.authority,
            advisory_limit: self.settings.advisory_limit,
        }
    }

    pub(super) fn request<'a>(
        &'a self,
        ctx: &WorkerContext<'a>,
        settings: &'a Value,
    ) -> Request<'a> {
        Request {
            model_id: &self.settings.model_id,
            settings,
            role: "semantic_preflight",
            cancel: ctx.control.cancel_signal(),
            drain: ctx.control.drain_signal(),
        }
    }
}
