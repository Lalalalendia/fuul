//! One account-bound, sequential publication queue. Never repeat an unknown create.
use super::{
    browser::RulatePage,
    flow::{self, Form},
    upload,
};
use fuul_source_core::publish_text::spread_publish_deadline;
use fuul_storage_core::{
    project_store::{
        publishing::{PublicationItem, PublicationPlan, PublicationTarget},
        ProjectStore,
    },
    Result,
};
use serde_json::{json, Value};
use std::collections::VecDeque;

pub trait PublishClock {
    /// Monotonic seconds from an arbitrary fixed epoch.
    fn now(&self) -> f64;
    fn stopped(&self) -> bool;
    /// Interruptible wait. False means stop requested.
    fn wait(&mut self, seconds: f64) -> bool;
}

#[derive(Clone, Copy)]
pub struct PublishPolicy {
    pub allow_gaps: bool,
    pub delay_seconds: f64,
    pub spread_seconds: f64,
}

impl PublishPolicy {
    pub(super) fn validate(self) -> Result<()> {
        if [self.delay_seconds, self.spread_seconds]
            .iter()
            .any(|v| !v.is_finite() || *v < 0.0)
        {
            return Err("invalid publication timing".into());
        }
        Ok(())
    }
}

#[derive(Clone, Copy)]
enum Step {
    Done(i64),
    Retry(&'static str),
    Uncertain(&'static str),
    Stopped,
}

fn step(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &impl PublishClock,
    target: &PublicationTarget,
    item: &PublicationItem,
) -> Result<Step> {
    if clock.stopped() {
        return Ok(Step::Stopped);
    }
    let form = Form {
        title: &item.title,
        paid: item.paid,
        delayed: item.delayed,
    };
    let mut id = store.publication_remote(target, item)?;
    if id == 0 {
        // The commit happens BEFORE any remote create, and the receipt is
        // persisted before cancellation checks or opening the editor.
        store.start_remote_create(target, item)?;
        id = match flow::create(page, target, &form) {
            Ok(id) => id,
            Err(error) => return Ok(Step::Uncertain(error)),
        };
        store.record_remote_created(target, item, id)?;
    }
    if clock.stopped() {
        return Ok(Step::Stopped);
    }
    if let Err(error) = flow::verify_metadata(page, target, &form, id) {
        return Ok(Step::Retry(error));
    }
    if clock.stopped() {
        return Ok(Step::Stopped);
    }
    if let Err(error) = upload::save(page, target, id, &item.html) {
        return Ok(Step::Retry(error));
    }
    // A verified remote write must be recorded even if stop arrived
    // while waiting for the response.
    store.record_verified_publication(target, item, id)?;
    Ok(Step::Done(id))
}

fn pace(
    clock: &mut impl PublishClock,
    policy: PublishPolicy,
    start: f64,
    slot: usize,
    attempt: u8,
    total: usize,
) -> Result<bool> {
    if clock.stopped() {
        return Ok(false);
    }
    if policy.spread_seconds > 0.0 && attempt == 0 {
        let due = spread_publish_deadline(start, slot, total, policy.spread_seconds)?;
        let now = clock.now();
        if !now.is_finite() {
            return Err("invalid monotonic clock".into());
        }
        return Ok(clock.wait((due - now).max(0.0)) && !clock.stopped());
    }
    Ok(true)
}

pub(super) fn wait_slot(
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

fn close_pending(store: &mut ProjectStore, plan: &PublicationPlan) -> Result<()> {
    for item in &plan.items {
        let row = store.get_chapter(plan.target.source, item.index)?;
        if row["publish_status"] == "publishing" {
            store.finish_publication_item(
                &plan.target,
                item,
                true,
                "Выкладка остановлена пользователем",
            )?;
        }
    }
    Ok(())
}

pub fn publish(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    plan: &PublicationPlan,
    policy: PublishPolicy,
) -> Result<Value> {
    policy.validate()?;
    if plan.items.is_empty() || (!plan.gaps.is_empty() && !policy.allow_gaps) {
        return Err("no ready chapters or unresolved publication gaps".into());
    }
    flow::authenticate(page, &plan.target)?;
    if clock.stopped() {
        return Ok(json!({"status":"STOPPED","results":[]}));
    }
    let start = clock.now();
    if !start.is_finite() {
        return Err("invalid monotonic clock".into());
    }
    store.begin_publication(plan, policy.allow_gaps)?;
    let (results, mut stopped) = run_queue(store, page, clock, plan, policy, start)?;
    let total = plan.items.len();
    if stopped || clock.stopped() {
        close_pending(store, plan)?;
        stopped = true;
    }
    let published = results
        .iter()
        .filter(|v| v["status"] == "published")
        .count();
    let failed = results.len() - published;
    Ok(
        json!({"status":if stopped {"STOPPED"} else if failed>0 {"FINISHED_WITH_FAILURES"} else {"FINISHED"},
        "published":published,"failed":failed,"selected":total,"results":results,
        "skipped":plan.skipped,"gaps":plan.gaps}),
    )
}

enum Disposition {
    Record(Value),
    Retry,
    Stop,
}

fn settle_step(
    store: &mut ProjectStore,
    plan: &PublicationPlan,
    slot: usize,
    attempt: u8,
    result: Step,
    stopped: bool,
) -> Result<Disposition> {
    let item = &plan.items[slot];
    Ok(match result {
        Step::Done(id) => Disposition::Record(
            json!({"chapter_index":item.index,"status":"published","rulate_chapter_id":id}),
        ),
        Step::Retry(_) if attempt == 0 && !stopped => Disposition::Retry,
        Step::Retry(error) | Step::Uncertain(error) => {
            let uncertain = matches!(result, Step::Uncertain(_));
            store.finish_publication_item(&plan.target, item, stopped, error)?;
            Disposition::Record(
                json!({"chapter_index":item.index,"status":if stopped {"stopped"} else {"failed"},
                "create_uncertain":uncertain,"error":error}),
            )
        }
        Step::Stopped => Disposition::Stop,
    })
}

fn run_queue(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    plan: &PublicationPlan,
    policy: PublishPolicy,
    start: f64,
) -> Result<(Vec<Value>, bool)> {
    let total = plan.items.len();
    let mut queue = (0..total).map(|slot| (slot, 0u8)).collect::<VecDeque<_>>();
    let mut results = Vec::new();
    let mut stopped = false;
    while let Some((slot, attempt)) = queue.pop_front() {
        if !pace(clock, policy, start, slot, attempt, total)? {
            stopped = true;
            break;
        }
        let item = &plan.items[slot];
        let result = step(store, page, clock, &plan.target, item)?;
        match settle_step(store, plan, slot, attempt, result, clock.stopped())? {
            Disposition::Record(row) => results.push(row),
            Disposition::Retry => {
                queue.push_back((slot, 1));
                continue;
            }
            Disposition::Stop => {
                stopped = true;
                break;
            }
        }
        if policy.spread_seconds == 0.0
            && policy.delay_seconds > 0.0
            && !queue.is_empty()
            && (!clock.wait(policy.delay_seconds) || clock.stopped())
        {
            stopped = true;
            break;
        }
    }
    Ok((results, stopped))
}
