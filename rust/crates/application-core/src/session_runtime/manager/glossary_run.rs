//! Public glossary entry point, isolated from the supervisor loop.
use super::SessionRuntime;
use crate::{
    session_runtime::glossary::{GlossaryDriver, GlossarySettings},
    types::{Error, Result},
};
use serde_json::{json, Value};
use std::sync::Arc;

impl SessionRuntime {
    /// Glossary sessions are isolated from chapter translation and repair.
    /// Return the effective canonical rows; explicit project promotion is
    /// a separate application operation.
    pub async fn run_glossary(self, settings: GlossarySettings) -> Result<Value> {
        if self.target.config.continue_repairs {
            return Err(Error::InvalidConfiguration);
        }
        let driver = GlossaryDriver::new(&self.target.config, settings, &self.queue)?;
        let mode = driver.mode().to_owned();
        let queue = self.queue.clone();
        let mut report = self.run(Arc::new(driver)).await?;
        report["canonical_glossary"] = json!(queue
            .glossary_rows(&mode, false)
            .map_err(|_| Error::Storage)?);
        Ok(report)
    }
}
