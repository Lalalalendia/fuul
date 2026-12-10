//! Explicit raw text entry; no book or chapter publication is involved.
use super::SessionRuntime;
use crate::{
    session_runtime::raw_text::{RawDriver, RawTextSettings},
    types::{Error, Result},
};
use serde_json::{json, Value};
use std::sync::Arc;

impl SessionRuntime {
    /// RuntimeConfig.epub is an existing immutable source/manifest file in
    /// this mode. Its contents need not be an EPUB; the actual text and
    /// per-task prompt are stored in the queue and bound separately.
    pub async fn run_raw_text(self, settings: RawTextSettings) -> Result<Value> {
        let driver = RawDriver::new(&self.target.config, settings, &self.queue)?;
        let queue = self.queue.clone();
        let mut report = self.run(Arc::new(driver)).await?;
        report["raw_text_results"] = json!(queue.raw_text_results().map_err(|_| Error::Storage)?);
        Ok(report)
    }
}
