//! Read/recovery admission, independent of browser launch.
use fuul_storage_core::{
    project_store::{
        publishing::{recovery::RecoverySelection, sync::SyncScope, PublicationPlan},
        ProjectStore,
    },
    Result,
};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    pub(super) now: String,
    consent: String,
    recovery: Option<RecoverySelection>,
}

pub(super) enum Mode {
    Toc,
    Text,
    Open,
    Discover,
    Recover(PublicationPlan, i64),
}

pub(super) struct Operation {
    pub(super) scope: SyncScope,
    pub(super) mode: Mode,
}

impl Request {
    pub(super) fn prepare(
        self,
        store: &ProjectStore,
        owner: i64,
        project: i64,
        site_user: i64,
    ) -> Result<Operation> {
        let scope = store.sync_scope(project, owner)?;
        if scope.site_user != site_user {
            return Err("account binding changed".into());
        }
        let mode = match (self.consent.as_str(), self.recovery) {
            ("OPEN_RULATE_BOOK", None) => Mode::Open,
            ("DISCOVER_RULATE_SOURCE", None) => Mode::Discover,
            ("SYNC_RULATE_TOC_ONLY", None) => Mode::Toc,
            ("SYNC_RULATE_TEXT_ONLY", None) => Mode::Text,
            ("RECOVER_RULATE_ID_ONLY", Some(selection)) => Mode::Recover(
                store.prepare_uncertain_recovery(project, owner, selection)?,
                selection.remote,
            ),
            _ => return Err("explicit Rulate read or recovery consent required".into()),
        };
        Ok(Operation { scope, mode })
    }
}
