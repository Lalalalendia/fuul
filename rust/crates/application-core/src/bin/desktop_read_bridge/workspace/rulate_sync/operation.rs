//! Validate explicit job selection, then dispatch existing read-only site protocols.
use fuul_application_core::{
    browser_runtime::BrowserSession,
    rulate_publishing::{
        recovery::recover_id,
        sync::{sync_texts, sync_toc, TextSyncPolicy},
        PublishClock, RulateBrowser,
    },
};
use fuul_storage_core::{
    project_store::{
        publishing::{recovery::RecoverySelection, sync::SyncScope, PublicationPlan},
        ProjectStore,
    },
    Result,
};
use serde::Deserialize;
use serde_json::Value;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    pub(super) now: String,
    consent: String,
    recovery: Option<RecoverySelection>,
}

enum Mode {
    Toc,
    Text,
    Recover(PublicationPlan, i64),
}

pub(super) struct Operation {
    scope: SyncScope,
    mode: Mode,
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

impl Operation {
    pub(super) fn execute(
        self,
        store: &mut ProjectStore,
        browser: &mut BrowserSession,
        clock: &mut impl PublishClock,
        stop: &dyn Fn() -> bool,
        now: chrono::NaiveDateTime,
    ) -> Result<Value> {
        let mut page =
            RulateBrowser::new(browser.page()?, self.scope.book, self.scope.site_user, stop)?;
        match self.mode {
            Mode::Toc => sync_toc(store, &mut page, clock, &self.scope, now, false),
            Mode::Text => {
                sync_toc(store, &mut page, clock, &self.scope, now, false)?;
                let scope = store.sync_scope(self.scope.project, self.scope.account)?;
                sync_texts(
                    store,
                    &mut page,
                    clock,
                    &scope,
                    TextSyncPolicy { delay_seconds: 1.5 },
                )
            }
            Mode::Recover(plan, remote) => recover_id(store, &mut page, clock, plan, remote, now),
        }
    }
}
