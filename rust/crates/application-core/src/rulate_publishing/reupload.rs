//! Sequential existing-ID replacements. Stop on any ambiguous remote mutation.
mod metadata;
#[cfg(test)]
mod tests;
mod text;
use super::{browser::RulatePage, flow, runner::PublishClock};
use fuul_storage_core::{
    project_store::{
        publishing::{ReuploadItem, ReuploadPlan},
        ProjectStore,
    },
    Result,
};
use serde_json::{json, Value};
use std::path::Path;

pub struct ReuploadPolicy<'a> {
    pub backup: &'a Path,
    pub allow_missing_backup: bool,
    pub delay_seconds: f64,
}

fn replace(page: &mut impl RulatePage, plan: &ReuploadPlan, item: &ReuploadItem) -> Result<Value> {
    let scope = plan.target();
    let before = metadata::read(page, scope, item.id())?;
    if before["title"] != item.title() {
        metadata::rename(page, scope, item.id(), item.title())?;
    }
    text::save(page, scope, item.id(), item.html())?;
    let after = metadata::read(page, scope, item.id())?;
    metadata::verify(&before, &after, item.title())?;
    text::confirm(page, scope, item.id(), item.html())?;
    Ok(after)
}

fn one(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    plan: &ReuploadPlan,
    item: &ReuploadItem,
) -> Result<Value> {
    store.check_reupload(plan, item)?;
    // Reauthenticate every target, not just the first chapter in a long batch.
    flow::authenticate(page, plan.target())?;
    if !item.old_body_available() {
        return Err("collect the old remote body before replacement".into());
    }
    text::guard_old(page, plan.target(), item.id(), item.old_html())?;
    let live = metadata::read(page, plan.target(), item.id())?;
    if live["title"] != item.old_title() {
        return Err("remote title differs from reviewed cached title".into());
    }
    store.begin_reupload(plan, item)?;
    let verified = replace(page, plan, item)?;
    store.record_verified_reupload(plan, item)?;
    Ok(
        json!({"rulate_chapter_id":item.id(),"status":"reuploaded","remote_is_paid":verified["paid"],
        "remote_is_delayed":verified["delayed"]}),
    )
}

pub fn reupload(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    plan: &ReuploadPlan,
    policy: ReuploadPolicy<'_>,
) -> Result<Value> {
    if !policy.delay_seconds.is_finite() || policy.delay_seconds < 0.0 {
        return Err("invalid reupload delay".into());
    }
    if clock.stopped() {
        return Ok(json!({"status":"STOPPED","results":[]}));
    }
    store.backup_reupload(plan, policy.backup, policy.allow_missing_backup)?;
    let mut results = Vec::new();
    let mut status = "FINISHED";
    for (index, item) in plan.items().iter().enumerate() {
        if clock.stopped() || (index > 0 && !clock.wait(policy.delay_seconds)) || clock.stopped() {
            status = "STOPPED";
            break;
        }
        match one(store, page, plan, item) {
            Ok(row) => results.push(row),
            Err(error) => {
                // Even if an earlier read failed, be conservative. The cached
                // backup and requested replacement remain available. No further
                // write or automatic retry of the destructive import bridge.
                results.push(
                    json!({"rulate_chapter_id":item.id(),"status":"requires_reconciliation",
                    "error":error.to_string()}),
                );
                status = "RECONCILIATION_REQUIRED";
                break;
            }
        }
    }
    Ok(json!({"status":status,"total":plan.items().len(),"results":results,"backup":policy.backup}))
}
