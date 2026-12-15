//! One shared sequential queue for live and recorded Rulate page adapters.
use super::{
    ads::publication::after_publish,
    browser::RulatePage,
    preflight,
    runner::{publish, PublishClock, PublishPolicy},
    sync::sync_toc,
};
use fuul_source_core::publish_text::spread_publish_deadline;
use fuul_storage_core::{
    project_store::{
        advertising::AdApproval,
        publishing::{PublicationPlan, PublicationTarget},
        ProjectStore,
    },
    Result,
};
use serde_json::{json, Value};

pub struct BatchOptions {
    pub timing: PublishPolicy,
    pub ads: AdApproval,
}

fn wait_slot(
    clock: &mut impl PublishClock,
    policy: PublishPolicy,
    started: f64,
    slot: usize,
    total: usize,
) -> Result<bool> {
    if clock.stopped() {
        return Ok(false);
    }
    let seconds = if policy.spread_seconds > 0.0 {
        let due = spread_publish_deadline(started, slot, total, policy.spread_seconds)?;
        let now = clock.now();
        if !now.is_finite() {
            return Err("invalid publication clock".into());
        }
        (due - now).max(0.0)
    } else if slot > 0 {
        policy.delay_seconds
    } else {
        0.0
    };
    Ok(clock.wait(seconds) && !clock.stopped())
}

fn refresh_after(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    target: &PublicationTarget,
    now: chrono::NaiveDateTime,
    result: &mut Value,
) {
    if result["published"].as_u64().unwrap_or(0) == 0 || clock.stopped() {
        return;
    }
    let snapshot = store
        .sync_scope(target.project, target.account)
        .and_then(|scope| sync_toc(store, page, clock, &scope, now, false));
    match snapshot {
        Ok(value) => result["post_sync"] = value,
        Err(error) => {
            result["post_sync_error"] = json!(error.to_string());
            result["status"] = json!(if clock.stopped() {
                "STOPPED"
            } else {
                "REVIEW_REQUIRED"
            });
        }
    }
}

/// Caller owns the approved plan, write lease and browser lifetime.
/// Use the original pacing formula but never continue after an uncertain item.
pub fn publish_batch(
    store: &mut ProjectStore,
    plan: PublicationPlan,
    options: BatchOptions,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    now: chrono::NaiveDateTime,
    mut progress: impl FnMut(usize, usize) -> Result<()>,
) -> Result<Value> {
    let policy = options.timing;
    policy.validate()?;
    if plan.items.is_empty() || (!plan.gaps.is_empty() && !policy.allow_gaps) {
        return Err("invalid sequential batch plan".into());
    }
    let started = clock.now();
    let total = plan.items.len();
    let mut results = Vec::new();
    let mut saved = 0usize;
    let mut status = "FINISHED";
    let mut single = policy;
    single.delay_seconds = 0.0;
    single.spread_seconds = 0.0;
    for (slot, item) in plan.items.into_iter().enumerate() {
        if !wait_slot(clock, policy, started, slot, total)? {
            status = "STOPPED";
            break;
        }
        let one = PublicationPlan {
            target: plan.target.clone(),
            items: vec![item],
            skipped: Vec::new(),
            gaps: plan.gaps.clone(),
        };
        if let Err(error) = preflight::check(store, &one, page, clock, now) {
            results.push(
                json!({"status":"REVIEW_REQUIRED","chapter_index":one.items[0].index,
                "error":error.to_string()}),
            );
            status = if clock.stopped() {
                "STOPPED"
            } else {
                "REVIEW_REQUIRED"
            };
            break;
        }
        let mut receipt = publish(store, page, clock, &one, single)?;
        if receipt["published"].as_u64() != Some(1) {
            results.push(receipt);
            status = if clock.stopped() {
                "STOPPED"
            } else {
                "REVIEW_REQUIRED"
            };
            break;
        }
        saved += 1;
        progress(saved, total)?;
        let id = receipt["results"][0]["rulate_chapter_id"]
            .as_i64()
            .filter(|id| *id > 0)
            .ok_or("missing durable publication receipt")?;
        let ad = after_publish(
            store,
            page,
            clock,
            &one.target,
            one.items[0].paid,
            id,
            &options.ads,
        )
        .unwrap_or_else(|error| json!({"status":"REVIEW_REQUIRED","error":error.to_string()}));
        let repair = ad["status"] == "REVIEW_REQUIRED" || ad["status"] == "STOPPED";
        receipt["advertisement"] = ad;
        results.push(receipt);
        if repair {
            status = if clock.stopped() {
                "STOPPED"
            } else {
                "REVIEW_REQUIRED"
            };
            break;
        }
    }
    let mut result = json!({"status":status,"published":saved,"selected":total,"results":results});
    refresh_after(store, page, clock, &plan.target, now, &mut result);
    Ok(result)
}
