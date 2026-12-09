//! One sticky Gemini model state for all keys within a session.
use crate::types::{Error, Result};
use fuul_provider_core::failover::Failover;
use serde_json::Value;
use std::sync::Mutex;

pub(crate) fn card<'a>(provider: &'a Value, id: &str) -> Option<&'a Value> {
    provider["models"]
        .as_object()?
        .values()
        .find(|card| card["id"].as_str() == Some(id))
}

#[derive(Default)]
pub(crate) struct ModelState {
    inner: Mutex<Option<Failover>>,
}

impl ModelState {
    pub(crate) fn select(&self, provider: &Value, requested: &str) -> Result<String> {
        let mut state = self.inner.lock().map_err(|_| Error::Admission)?;
        if let Some(active) = state.as_ref().and_then(Failover::active) {
            return Ok(active.to_owned());
        }
        if card(provider, requested).is_none() {
            return Err(Error::InvalidConfiguration);
        }
        state.get_or_insert_with(|| Failover::new(&provider["model_failover"], requested));
        Ok(requested.to_owned())
    }

    pub(crate) fn success(&self, actual: &str) -> Result<()> {
        if let Some(state) = self.inner.lock().map_err(|_| Error::Admission)?.as_mut() {
            state.success(actual);
        }
        Ok(())
    }

    pub(crate) fn transient(
        &self,
        provider: &Value,
        actual: &str,
        error: &Value,
    ) -> Result<Value> {
        let mut state = self.inner.lock().map_err(|_| Error::Admission)?;
        let state = state.as_mut().ok_or(Error::Admission)?;
        Ok(state.transient_with_models(actual, error, |id| card(provider, id).is_some()))
    }

    pub(crate) fn snapshot(&self) -> Result<Value> {
        Ok(self
            .inner
            .lock()
            .map_err(|_| Error::Admission)?
            .as_ref()
            .map(|state| state.state().clone())
            .unwrap_or(Value::Null))
    }
}
