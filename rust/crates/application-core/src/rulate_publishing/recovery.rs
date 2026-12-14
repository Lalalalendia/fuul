//! Read-only live verification before accepting a lost create receipt.
use super::{
    batch::verify_toc,
    browser::RulatePage,
    flow::{verify_metadata, Form},
    runner::PublishClock,
    sync::read_toc,
    upload::guard_retained,
};
use fuul_storage_core::{
    project_store::{publishing::PublicationPlan, ProjectStore},
    Result,
};
use serde_json::{json, Value};

pub fn recover_id(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    mut plan: PublicationPlan,
    id: i64,
    now: chrono::NaiveDateTime,
) -> Result<Value> {
    if plan.items.len() != 1 || plan.items[0].remote_id != 0 || id <= 0 {
        return Err("invalid lost receipt plan".into());
    }
    let scope = store.sync_scope(plan.target.project, plan.target.account)?;
    let toc = read_toc(page, clock, &scope, now)?;
    plan.items[0].remote_id = id;
    verify_toc(store, &plan, &toc)?;
    plan.items[0].remote_id = 0;
    let item = &plan.items[0];
    let form = Form {
        title: &item.title,
        paid: item.paid,
        delayed: item.delayed,
    };
    verify_metadata(page, &plan.target, &form, id)?;
    guard_retained(page, &plan.target, id, &item.html)?;
    if clock.stopped() {
        return Err("recovery stopped before local receipt".into());
    }
    store.attach_uncertain_receipt(&plan, id)?;
    Ok(json!({"recovered":id,"chapter_index":item.index,"published":false,"remote_writes":0}))
}
