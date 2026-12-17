//! Local Erolate ledger mutations share the existing verified writer lease.
use super::session::FixtureWriteSession;
use crate::{
    project_store::{erolate, workspace_exchange::check_workspace_with_writer},
    Result,
};
use serde_json::Value;

impl FixtureWriteSession {
    pub const MAX_EROLATE_AD_PROJECTS: usize = erolate::MAX_AD_PROJECTS;
    pub const MAX_EROLATE_AD_TASKS: usize = erolate::MAX_AD_TASKS;

    pub fn edit_erolate(&mut self, owner: i64, request: erolate::Request) -> Result<Value> {
        check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before Erolate write".into());
        }
        erolate::apply(&self.root, &self.store.conn, owner, request)
    }

    /// Review under the existing exclusive writer lease, without reacquiring it.
    pub fn review_erolate_ad_batch(
        &self,
        owner: i64,
        link: i64,
        mode: &str,
        ids: &[i64],
    ) -> Result<Value> {
        check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before Erolate review".into());
        }
        erolate::review_scoped(&self.root, &self.store.conn, owner, link, mode, ids)
    }

    /// One explicitly reviewed chapter; the borrowed session retains the lease.
    pub fn prepare_erolate_ad(
        &mut self,
        owner: i64,
        link: i64,
        project: i64,
        chapter: i64,
        mode: &str,
        expected: &str,
    ) -> Result<erolate::AdWrite<'_>> {
        check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before Erolate write".into());
        }
        erolate::AdWrite::prepare(
            &self.root,
            &self.store.conn,
            owner,
            link,
            project,
            chapter,
            mode,
            expected,
        )
    }

    /// Recheck exactly one task from the fully admitted batch, never add new work.
    pub fn prepare_reviewed_erolate_ad(
        &mut self,
        owner: i64,
        link: i64,
        project: i64,
        chapter: i64,
        mode: &str,
        task: &Value,
    ) -> Result<erolate::AdWrite<'_>> {
        check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before Erolate write".into());
        }
        erolate::AdWrite::prepare_task(
            &self.root,
            &self.store.conn,
            owner,
            link,
            project,
            chapter,
            mode,
            task,
        )
    }

    /// Retained journal reconciliation is a read-back only operation.
    pub fn recover_erolate_ad(
        &mut self,
        owner: i64,
        link: i64,
        project: i64,
        chapter: i64,
    ) -> Result<erolate::AdWrite<'_>> {
        check_workspace_with_writer(&self.root, &self._lease)?;
        if !self.writes_available() {
            return Err("workspace recovery required before Erolate reconciliation".into());
        }
        erolate::AdWrite::recover(&self.root, &self.store.conn, owner, link, project, chapter)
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
