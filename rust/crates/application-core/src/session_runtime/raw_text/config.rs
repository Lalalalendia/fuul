//! Leaf raw text session configuration and admission.
use super::super::{snapshot::RuntimeConfig, worker::WorkerContext};
use crate::{
    raw_text_worker::RawPromptSettings,
    types::{Error, Request, Result},
};
use fuul_source_core::chapter_context::sha;
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};
use std::time::Duration;

pub struct RawTextSettings {
    pub model_id: String,
    pub request: Value,
    pub prompt: RawPromptSettings,
    pub allow_provider: bool,
    pub retry_delay: Duration,
    pub max_transient_retries: u32,
}

impl RawTextSettings {
    pub(crate) fn scope(&self, config: &RuntimeConfig) -> Result<String> {
        Ok(sha(&json!([
            self.prompt.scope(&self.model_id, &self.request),
            config.project.canonicalize().map_err(|_| Error::Storage)?,
            config.epub.canonicalize().map_err(|_| Error::Storage)?
        ])
        .to_string()))
    }
}

pub(crate) struct RawDriver {
    pub(super) settings: RawTextSettings,
}

impl RawDriver {
    pub(crate) fn new(
        config: &RuntimeConfig,
        settings: RawTextSettings,
        queue: &Queue,
    ) -> Result<Self> {
        if config.continue_repairs
            || settings.model_id.is_empty()
            || !settings.request.is_object()
            || !matches!(
                settings.prompt.authority["status"].as_str(),
                Some("READY" | "READY_WITH_WARNINGS" | "EMPTY_EXPECTED")
            )
            || settings.retry_delay.is_zero()
            || settings.retry_delay > Duration::from_secs(3600)
            || settings.max_transient_retries == 0
        {
            return Err(Error::InvalidConfiguration);
        }
        queue
            .bind_raw_text_session(&settings.scope(config)?)
            .map_err(|_| Error::InvalidConfiguration)?;
        Ok(Self { settings })
    }

    pub(super) fn request<'a>(
        &'a self,
        ctx: &WorkerContext<'a>,
        settings: &'a Value,
    ) -> Request<'a> {
        Request {
            model_id: &self.settings.model_id,
            settings,
            role: "translation",
            cancel: ctx.control.cancel_signal(),
            drain: ctx.control.drain_signal(),
        }
    }
}
