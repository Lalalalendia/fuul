//! Local Erolate ledger mutations share the existing verified writer lease.
use super::session::FixtureWriteSession;
use crate::{
    project_store::{erolate, workspace_exchange::check_workspace_with_writer},
    Result,
};
use serde_json::Value;

impl FixtureWriteSession {
    pub fn edit_erolate(&mut self, owner: i64, request: erolate::Request) -> Result<Value> {
        check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before Erolate write".into());
        }
        erolate::apply(&self.root, &self.store.conn, owner, request)
    }
}
