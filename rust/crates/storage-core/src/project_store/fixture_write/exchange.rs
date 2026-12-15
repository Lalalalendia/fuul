//! Reimport only through the common verified backup and writer lease.
use super::session::FixtureWriteSession;
use crate::{
    project_store::workspace_exchange::{self, Scope},
    Result,
};
use serde_json::Value;
use std::path::Path;

impl FixtureWriteSession {
    pub fn import_ready_workspace(
        &mut self,
        scope: Scope,
        path: &Path,
        expected: &str,
        replace: bool,
    ) -> Result<Value> {
        workspace_exchange::check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before ready import".into());
        }
        workspace_exchange::ready::apply(&mut self.store, scope, path, replace, expected)
    }

    pub fn import_workspace_exchange(
        &mut self,
        scope: Scope,
        path: &Path,
        now: &str,
        expected: &str,
        allow_other: bool,
    ) -> Result<Value> {
        workspace_exchange::check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before exchange".into());
        }
        workspace_exchange::apply(&mut self.store, scope, path, now, expected, allow_other)
    }
}
