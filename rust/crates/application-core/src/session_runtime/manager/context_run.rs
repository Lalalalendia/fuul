//! Public context-only managed session entry point.
use super::SessionRuntime;
use crate::{
    session_runtime::context::{ContextDriver, ContextSettings},
    types::Result,
};
use serde_json::Value;
use std::sync::Arc;

impl SessionRuntime {
    pub async fn run_context(self, settings: ContextSettings) -> Result<Value> {
        let driver = ContextDriver::new(&self.target.config, settings, &self.queue)?;
        self.run(Arc::new(driver)).await
    }
}
