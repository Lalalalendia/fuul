//! Public glossary entry point, isolated from the supervisor loop.
use super::SessionRuntime;
use crate::{
    session_runtime::glossary::{GlossaryDriver, GlossarySettings},
    types::{Error, Result},
};
use fuul_storage_core::project_store::GlossaryProject;
use serde_json::{json, Value};
use std::sync::Arc;

impl SessionRuntime {
    /// Full project-owned session: seed the original local glossary, run
    /// the managed queue, and promote only a successfully saved terminal run.
    pub async fn run_glossary_for_project(
        self,
        settings: GlossarySettings,
        project: GlossaryProject,
    ) -> Result<Value> {
        let folder = self.target.config.project.clone();
        let mode = settings.prompt_settings["glossary_merge_mode"]
            .as_str()
            .unwrap_or("supplement")
            .to_owned();
        let scope = project.scope(&folder, &mode).map_err(|_| Error::Storage)?;
        if self.target.config.snapshot.is_file() {
            self.queue
                .check_glossary_project(&scope)
                .map_err(|_| Error::InvalidConfiguration)?;
        } else {
            let initial = project.initial_rows(&folder).map_err(|_| Error::Storage)?;
            self.queue
                .bind_glossary_project(&scope, &initial)
                .map_err(|_| Error::Storage)?;
        }
        let queue = self.queue.clone();
        let mut report = self.run_glossary(settings).await?;
        if report["status"] == "EXECUTION_FINISHED" && report["snapshot_saved"] == true {
            match queue
                .export_project_glossary(&scope, &mode)
                .and_then(|export| project.promote(&folder, &export))
            {
                Ok(saved) => report["project_glossary"] = saved,
                Err(error) => {
                    report["status"] = json!("GLOSSARY_PROMOTION_BLOCKED");
                    report["project_glossary"] =
                        json!({"status":"LOCAL_COMMIT_BLOCKED","reason":error.to_string()});
                }
            }
        }
        Ok(report)
    }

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
