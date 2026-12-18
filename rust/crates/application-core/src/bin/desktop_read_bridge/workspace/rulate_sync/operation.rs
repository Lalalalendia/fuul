//! Dispatch an admitted read-only or recovery request on an account-bound page.
use super::selection::{Mode, Operation};
use fuul_application_core::rulate_publishing::{
    recovery::recover_id,
    sync::{discover_source, sync_texts, sync_toc, TextSyncPolicy},
    PublishClock, RulatePage,
};
use fuul_storage_core::{project_store::ProjectStore, Result};
use serde_json::Value;

impl Operation {
    pub(super) fn execute(
        self,
        store: &mut ProjectStore,
        page: &mut impl RulatePage,
        clock: &mut impl PublishClock,
        now: chrono::NaiveDateTime,
    ) -> Result<Value> {
        match self.mode {
            Mode::Open => Err("manual book opening requires an owned browser".into()),
            Mode::Discover => discover_source(store, page, clock, &self.scope),
            Mode::Toc => sync_toc(store, page, clock, &self.scope, now, false),
            Mode::Text => {
                sync_toc(store, page, clock, &self.scope, now, false)?;
                let scope = store.sync_scope(self.scope.project, self.scope.account)?;
                sync_texts(
                    store,
                    page,
                    clock,
                    &scope,
                    TextSyncPolicy { delay_seconds: 1.5 },
                )
            }
            Mode::Recover(plan, remote) => recover_id(store, page, clock, plan, remote, now),
        }
    }
}
