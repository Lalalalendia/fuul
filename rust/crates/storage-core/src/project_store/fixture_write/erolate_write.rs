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

    /// The browser worker passes its own observed rows after explicit review.
    /// The generic local JSON request cannot advance the remote sync time.
    pub fn settle_erolate_catalog(
        &mut self,
        owner: i64,
        link: i64,
        expected: &str,
        rows: &[erolate::CatalogBook],
        complete: bool,
    ) -> Result<Value> {
        check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before Erolate write".into());
        }
        erolate::settle(
            &self.root,
            &self.store.conn,
            owner,
            link,
            expected,
            rows,
            complete,
        )
    }
}
