//! Bind the shared batch runner to the actual authorized browser.
use fuul_application_core::{
    browser_runtime::BrowserSession,
    desktop_job_wire::emit,
    rulate_publishing::{
        batch::{publish_batch, BatchOptions},
        PublishClock, RulateBrowser,
    },
};
use fuul_storage_core::{
    project_store::{publishing::PublicationPlan, ProjectStore},
    Result,
};
use serde_json::{json, Value};

pub(super) fn execute(
    store: &mut ProjectStore,
    plan: PublicationPlan,
    options: BatchOptions,
    browser: &mut BrowserSession,
    clock: &mut impl PublishClock,
    stop: &dyn Fn() -> bool,
    now: chrono::NaiveDateTime,
) -> Result<Value> {
    let mut page = RulateBrowser::new(
        browser.page()?,
        plan.target.book,
        plan.target.site_user,
        stop,
    )?;
    publish_batch(
        store,
        plan,
        options,
        &mut page,
        clock,
        now,
        |done, total| emit(&json!({"event":"progress","done":done,"total":total})),
    )
}
