//! Only fetch unsynced text. Persist completed work before stopping on uncertain reads.
use super::fragments;
use crate::rulate_publishing::{browser::RulatePage, runner::PublishClock};
use fuul_storage_core::{
    project_store::{
        publishing::sync::{SyncScope, TextObservation},
        ProjectStore,
    },
    Result,
};
use serde_json::{json, Value};

pub struct TextSyncPolicy {
    pub delay_seconds: f64,
}

fn flush(
    store: &mut ProjectStore,
    scope: &SyncScope,
    buffer: &mut Vec<TextObservation>,
) -> Result<()> {
    store.apply_rulate_text_batch(scope, buffer)?;
    buffer.clear();
    Ok(())
}

pub fn sync_texts(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    scope: &SyncScope,
    policy: TextSyncPolicy,
) -> Result<Value> {
    if !policy.delay_seconds.is_finite() || !(1.5..=3600.0).contains(&policy.delay_seconds) {
        return Err("sync requires a finite request interval of at least 1.5 seconds".into());
    }
    let counts = store.rulate_sync_counts(scope.project)?;
    let total = counts["total"].as_u64().unwrap_or(0);
    if total == 0 {
        return Err("synchronize TOC first".into());
    }
    let targets = store.rulate_text_targets(scope)?;
    let attempted = targets.len();
    let mut buffer = Vec::new();
    let mut done = 0usize;
    let mut stopped = false;
    let mut error = None;
    for target in targets {
        if clock.stopped() || !clock.wait(policy.delay_seconds) {
            stopped = true;
            break;
        }
        match fragments::read(page, clock, scope, &target, policy.delay_seconds) {
            Ok(html) => {
                buffer.push(TextObservation::Saved(target, html));
                done += 1;
            }
            Err(message) => {
                if clock.stopped() {
                    stopped = true;
                } else {
                    // Unknown navigation/HTTP responses may be site-wide limits.
                    // Never continue through every remaining URL after such an error.
                    buffer.push(TextObservation::Failed(target, message.clone()));
                    error = Some(message);
                }
                break;
            }
        }
        if buffer.len() >= 25 {
            flush(store, scope, &mut buffer)?;
        }
    }
    flush(store, scope, &mut buffer)?;
    Ok(
        json!({"status":if stopped {"STOPPED"} else if error.is_some() {"REVIEW_REQUIRED"} else {"FINISHED"},
        "mode":"text","project_id":scope.project,"total":total,"attempted":attempted,
        "skipped":total.saturating_sub(attempted as u64),"done":done,"failed":usize::from(error.is_some()),"error":error}),
    )
}
