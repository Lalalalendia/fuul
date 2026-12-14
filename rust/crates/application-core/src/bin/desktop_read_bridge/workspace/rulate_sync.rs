//! Read stable remote TOC and update local cache without deletion.
use super::{
    rulate_job::{local_time, request},
    rulate_session::Session,
};
use fuul_application_core::{
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::{recovery::recover_id, sync::sync_toc, RulateBrowser},
};
use fuul_storage_core::{
    project_store::{publishing::recovery::RecoverySelection, ProjectStore},
    Result,
};
use serde::Deserialize;
use serde_json::json;
use std::{ffi::OsStr, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    now: String,
    consent: String,
    recovery: Option<RecoverySelection>,
}

impl Request {
    fn valid(&self) -> bool {
        matches!(
            (self.consent.as_str(), self.recovery.is_some()),
            ("SYNC_RULATE_TOC_ONLY", false) | ("RECOVER_RULATE_ID_ONLY", true)
        )
    }

    fn prepare(
        &self,
        store: &ProjectStore,
        session: &Session,
    ) -> Result<Option<fuul_storage_core::project_store::publishing::PublicationPlan>> {
        self.recovery
            .map(|selection| {
                store.prepare_uncertain_recovery(session.project, session.owner, selection)
            })
            .transpose()
    }
}

pub(super) fn run(root: &Path, owner: &OsStr, project: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    let now = local_time(&req.now)?;
    if !req.valid() {
        return Err("explicit TOC read or lost receipt recovery consent required".into());
    }
    let (session, mut writer) = Session::open(root, owner, project)?;
    let project = session.project;
    let store = writer.workspace_publication_store()?;
    let scope = store.sync_scope(project, session.owner)?;
    if scope.site_user != session.site_id {
        return Err("account binding changed".into());
    }
    let recovery = req.prepare(store, &session)?;
    if !acknowledge("sync_toc", 0, 1)? {
        return emit(&json!({"event":"sync_finished","status":"CANCELLED","project":project}));
    }
    let result = session.with_browser(driver, |browser, clock, stop| {
        let mut page = RulateBrowser::new(browser.page()?, scope.book, session.site_id, stop)?;
        if let (Some(plan), Some(selection)) = (recovery, req.recovery) {
            recover_id(store, &mut page, clock, plan, selection.remote, now)
        } else {
            sync_toc(store, &mut page, clock, &scope, now, false)
        }
    })?;
    emit(&json!({"event":"sync_finished","status":"SETTLED","project":project,"result":result}))
}
