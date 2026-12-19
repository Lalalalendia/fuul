//! Apply exact reviewed tasks in one browser session.
use fuul_application_core::{
    browser_runtime::WebDriver,
    desktop_job_wire::emit,
    rulate_publishing::{ads::apply_ad, PublishClock, RulateBrowser},
};
use fuul_storage_core::{
    project_store::{advertising::AdTask, ProjectStore},
    Result,
};
use serde_json::{json, Value};

pub(super) fn execute(
    store: &mut ProjectStore,
    page: &mut WebDriver,
    clock: &mut impl PublishClock,
    stop: &dyn Fn() -> bool,
    tasks: &[AdTask],
    site_user: i64,
    delay: f64,
) -> Result<Value> {
    let mut saved = 0usize;
    let mut status = "FINISHED";
    let mut failed = Value::Null;
    for task in tasks {
        if stop() || (saved > 0 && !clock.wait(delay)) || stop() {
            status = "STOPPED";
            break;
        }
        let mut browser = RulateBrowser::new(page, task.book(), site_user, stop)?;
        if let Err(error) = apply_ad(store, &mut browser, task) {
            status = if stop() { "STOPPED" } else { "REVIEW_REQUIRED" };
            failed = json!({"project":task.owner(),"chapter":task.chapter(),
                "error":error.to_string().chars().take(300).collect::<String>()});
            break;
        }
        saved += 1;
        emit(&json!({"event":"progress","done":saved,"total":tasks.len()}))?;
    }
    Ok(json!({"status":status,"saved":saved,"total":tasks.len(),"failed":failed}))
}
