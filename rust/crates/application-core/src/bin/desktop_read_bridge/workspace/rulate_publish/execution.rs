//! Sequential publication under the already approved immutable local plan.
use fuul_application_core::{
    browser_runtime::BrowserSession,
    desktop_job_wire::emit,
    rulate_publishing::{publish, sync::read_toc, PublishClock, PublishPolicy, RulateBrowser},
};
use fuul_storage_core::{
    project_store::{publishing::PublicationPlan, ProjectStore},
    Result,
};
use serde_json::{json, Value};
use std::collections::BTreeSet;

fn verify_toc(store: &ProjectStore, plan: &PublicationPlan, toc: &Value) -> Result<()> {
    let rows = toc["chapters"].as_array().ok_or("missing remote TOC")?;
    let count = store.get_project(plan.target.project)?["rulate_chapter_count"].as_u64();
    let local = store.published_toc(plan.target.project)?;
    let ids = |rows: &[Value]| -> Result<BTreeSet<i64>> {
        rows.iter()
            .map(|row| row["rulate_chapter_id"].as_i64().ok_or("missing remote ID".into()))
            .collect()
    };
    if count != Some(rows.len() as u64) || ids(&local)? != ids(rows)? {
        return Err("remote TOC differs from cached IDs; synchronize first".into());
    }
    let item = &plan.items[0];
    let number = fuul_source_core::rulate_snapshot::chapter_number(&item.title)?;
    if number != Some(item.index) {
        return Err("pilot requires a canonical chapter number".into());
    }
    let title = item.title.trim().to_lowercase();
    if rows.iter().any(|row| {
        row["chapter_number"].as_i64() == number
            || row["chapter_title"]
                .as_str()
                .is_some_and(|s| s.trim().to_lowercase() == title)
    }) {
        return Err("remote TOC already contains this chapter; reconcile first".into());
    }
    Ok(())
}

pub(super) fn execute(
    store: &mut ProjectStore,
    plan: PublicationPlan,
    policy: PublishPolicy,
    browser: &mut BrowserSession,
    clock: &mut impl PublishClock,
    stop: &dyn Fn() -> bool,
    now: chrono::NaiveDateTime,
) -> Result<Value> {
    let total = plan.items.len();
    let mut page = RulateBrowser::new(
        browser.page()?,
        plan.target.book,
        plan.target.site_user,
        stop,
    )?;
    let mut results = Vec::new();
    let mut saved = 0usize;
    let mut status = "FINISHED";
    for item in plan.items {
        if clock.stopped() {
            status = "STOPPED";
            break;
        }
        let one = PublicationPlan {
            target: plan.target.clone(),
            items: vec![item],
            skipped: Vec::new(),
            gaps: plan.gaps.clone(),
        };
        let scope = store.sync_scope(one.target.project, one.target.account)?;
        let toc = read_toc(&mut page, clock, &scope, now)?;
        verify_toc(store, &one, &toc)?;
        let receipt = publish(store, &mut page, clock, &one, policy)?;
        let published = receipt["published"].as_u64() == Some(1);
        results.push(receipt);
        if !published {
            status = if clock.stopped() { "STOPPED" } else { "REVIEW_REQUIRED" };
            break;
        }
        saved += 1;
        emit(&json!({"event":"progress","done":saved,"total":total}))?;
        if saved < total && !clock.wait(policy.delay_seconds) {
            status = "STOPPED";
            break;
        }
    }
    Ok(json!({"status":status,"published":saved,"selected":total,"results":results}))
}
