//! Journal before remote writes and verify the whole fragment list after reload.
use super::{dom, editor};
use crate::rulate_publishing::browser::RulatePage;
use fuul_storage_core::{
    project_store::{advertising::AdTask, ProjectStore},
    Result,
};
use serde_json::{json, Value};

/// The caller owns an account-scoped browser and explicitly approved task.
/// On any ambiguous failure the durable intent remains set and a retry is blocked.
pub fn apply_ad(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    task: &AdTask,
) -> Result<Value> {
    store.check_ad_task(task)?;
    dom::open(page, task)?;
    let before = dom::observe(page)?;
    let target = dom::select(&before)?;
    let unchanged = matches!(target,dom::Target::Existing(i) if before[i]["html"]==task.html());
    if !unchanged {
        editor::ready(page)?;
    }
    store.begin_ad_write(task)?;
    let action = if unchanged {
        "unchanged"
    } else {
        editor::edit(page, &before, target)?;
        editor::save(page, task.html())?;
        dom::open(page, task)?;
        let after = dom::observe(page)?;
        dom::verify(&before, &after, target, task.html())?;
        match target {
            dom::Target::Existing(_) => "replace",
            dom::Target::Append(_) => "create",
        }
    };
    let id = store.record_verified_ad(task, action)?;
    Ok(
        json!({"ad_id":id,"owner_project_id":task.owner(),"rulate_chapter_id":task.chapter(),"action":action}),
    )
}
