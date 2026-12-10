//! Explicit context-aware translation entry point.
use super::SessionRuntime;
use crate::{
    session_runtime::{
        project::{config::ProjectSettings, ProjectDriver},
        snapshot::wall_time,
    },
    types::{Error, Result},
};
use fuul_storage_core::queue::context_tasks::ContextRules;
use serde_json::{json, Value};
use std::sync::Arc;

impl SessionRuntime {
    /// The caller resolves the latest predecessor dependencies from the
    /// project source store. Require every selected chapter to have a
    /// matching snapshot before allowing paid translation.
    pub async fn run_project_with_context(
        self,
        mut settings: ProjectSettings,
        predecessors: &Value,
    ) -> Result<Value> {
        if !settings.context_enabled
            || !matches!(
                settings.authority["status"].as_str(),
                Some("READY" | "READY_WITH_WARNINGS" | "EMPTY_EXPECTED")
            )
        {
            return Err(Error::InvalidConfiguration);
        }
        let rules = ContextRules {
            project: &self.target.config.project,
            epub: &self.target.config.epub,
            glossary: &settings.glossary,
            versions: &settings.versions,
            authority: &settings.authority,
            advisory_limit: settings.advisory_limit,
        };
        let prepared = self
            .queue
            .prepare_translation_preflight(rules, predecessors, wall_time()?)
            .map_err(|_| Error::Storage)?;
        settings.snapshots = prepared.snapshots;
        settings.glossary = prepared.glossary;
        let ledger = prepared.ledger;
        let bindings = ledger["bindings"].as_object().map_or(0, |v| v.len());
        // Original preparation recomputes empty-confirmed after adding
        // ephemeral bindings. Never invent permanent canonical entries.
        if bindings > 0 && settings.authority["status"] == "EMPTY_EXPECTED" {
            settings.authority["status"] = json!("READY");
            settings.authority["source"] = json!("semantic_session");
        }
        let driver = ProjectDriver::new(&self.target.config, settings)?;
        let mut report = self.run(Arc::new(driver)).await?;
        report["semantic_session"] = json!({
            "ledger_fingerprint":ledger["ledger_fingerprint"],
            "bindings":bindings,
            "conflicts":ledger["conflicts"].as_array().map_or(0,|v|v.len()),
            "suspicious":ledger["suspicious_observations"].as_array().map_or(0,|v|v.len())
        });
        Ok(report)
    }
}
