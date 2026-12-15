//! Sequential existing fragment repairs; no automatic retry after ambiguity.
use super::runner::apply_ad;
use crate::rulate_publishing::{browser::RulatePage, runner::PublishClock};
use fuul_storage_core::{
    project_store::{advertising::AdTask, ProjectStore},
    Result,
};
use serde_json::{json, Value};

pub fn maintain(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    tasks: &[AdTask],
    delay: f64,
    mut progress: impl FnMut(usize) -> Result<()>,
) -> Result<Value> {
    if tasks.is_empty()
        || tasks.len() > 32
        || !delay.is_finite()
        || !(0.0..=3600.0).contains(&delay)
    {
        return Err("invalid advertisement maintenance batch".into());
    }
    let mut results = Vec::new();
    let mut saved = 0usize;
    let mut status = "FINISHED";
    for (index, task) in tasks.iter().enumerate() {
        if clock.stopped() || index > 0 && !clock.wait(delay) || clock.stopped() {
            status = "STOPPED";
            break;
        }
        match apply_ad(store, page, task) {
            Ok(row) => {
                results.push(row);
                saved += 1;
                progress(saved)?;
            }
            Err(error) => {
                results.push(json!({"rulate_chapter_id":task.chapter(),"error":error.to_string()}));
                status = if clock.stopped() {
                    "STOPPED"
                } else {
                    "REVIEW_REQUIRED"
                };
                break;
            }
        }
    }
    Ok(json!({"status":status,"saved":saved,"total":tasks.len(),"results":results}))
}
