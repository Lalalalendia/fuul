//! The normal verified writer lease remains the only source monitor write authority.
use super::session::FixtureWriteSession;
use crate::{
    project_store::{
        source_monitor,
        workspace_exchange::{check_workspace_with_writer, Scope},
    },
    Result,
};
use serde_json::Value;

impl FixtureWriteSession {
    pub fn save_source_monitor(
        &mut self,
        scope: Scope,
        before: &Value,
        remote: Vec<Value>,
        now: i64,
        hours: i64,
    ) -> Result<Value> {
        check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before monitor write".into());
        }
        source_monitor::save(
            &mut self.store,
            &self.root,
            scope,
            before,
            remote,
            now,
            hours,
        )
    }

    pub fn save_source_monitor_failure(
        &mut self,
        scope: Scope,
        before: &Value,
        now: i64,
        error: &str,
    ) -> Result<Value> {
        check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before monitor write".into());
        }
        source_monitor::save_failure(&mut self.store, &self.root, scope, before, now, error)
    }

    /// Local settings only. Explicit old flag and source scope are mandatory.
    pub fn set_source_monitor_flag(
        &mut self,
        scope: Scope,
        expected: bool,
        enabled: bool,
    ) -> Result<()> {
        check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before monitor write".into());
        }
        source_monitor::set_monitor_flag(&mut self.store, &self.root, scope, expected, enabled)
    }
}
