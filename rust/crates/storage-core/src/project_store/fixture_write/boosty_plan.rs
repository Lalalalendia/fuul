//! Ordinary workspace plan writes through the existing common writer lease.
use super::session::{regular, FixtureWriteSession};
use crate::{project_store::boosty::workspace_plan::WorkspacePlan, Result};
use serde_json::Value;
use std::fs;

impl FixtureWriteSession {
    pub fn save_boosty_workspace_plan(
        &mut self,
        owner: i64,
        project: i64,
        request: &WorkspacePlan,
        now: &str,
        expected: &str,
    ) -> Result<Value> {
        let marker = self.root.join(".fuul-workspace-ready");
        regular(&marker)?;
        if fs::metadata(&marker)?.len() != 24
            || fs::read(&marker)? != b"FUUL local workspace v1\n"
            || !self.writes_available()
        {
            return Err("ordinary writable workspace required".into());
        }
        self.store
            .save_workspace_boosty(owner, project, request, now, expected)
    }
}
