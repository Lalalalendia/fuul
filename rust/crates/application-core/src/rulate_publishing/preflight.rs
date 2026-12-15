//! Shared complete TOC and retained body checks before any chapter mutation.
use super::{
    browser::RulatePage,
    runner::PublishClock,
    sync::{read_toc, sync_toc},
    upload,
};
use fuul_storage_core::{
    project_store::{
        publishing::{PublicationPlan, PublicationTarget},
        ProjectStore,
    },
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
            .map(|row| {
                row["rulate_chapter_id"]
                    .as_i64()
                    .ok_or("missing remote ID".into())
            })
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
    verify_chapter(rows, item.remote_id, number, &title)
}

fn verify_chapter(rows: &[Value], remote: i64, number: Option<i64>, title: &str) -> Result<()> {
    let mut matched = false;
    for row in rows {
        let same_number = row["chapter_number"].as_i64() == number;
        let same_title = row["chapter_title"]
            .as_str()
            .is_some_and(|s| s.trim().to_lowercase() == title);
        let same_id = remote > 0 && row["rulate_chapter_id"].as_i64() == Some(remote);
        if same_id && same_number && same_title && !matched {
            matched = true;
        } else if same_id || same_number || same_title {
            return Err("remote TOC chapter identity conflict; reconcile first".into());
        }
    }
    if remote > 0 && !matched {
        return Err("retained chapter ID missing from remote TOC".into());
    }
    Ok(())
}

pub(super) fn check(
    store: &ProjectStore,
    plan: &PublicationPlan,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    now: chrono::NaiveDateTime,
) -> Result<()> {
    let scope = store.sync_scope(plan.target.project, plan.target.account)?;
    let toc = read_toc(page, clock, &scope, now)?;
    verify_toc(store, plan, &toc)?;
    let item = &plan.items[0];
    if item.remote_id > 0 {
        upload::guard_retained(page, &plan.target, item.remote_id, &item.html)?;
    }
    Ok(())
}

pub(super) fn refresh_after(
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

#[cfg(test)]
mod tests {
    use super::verify_chapter;
    use serde_json::json;

    #[test]
    fn known_id_is_not_a_new_create() {
        let rows =
            vec![json!({"rulate_chapter_id":73,"chapter_number":5,"chapter_title":"Глава 5"})];
        assert!(verify_chapter(&rows, 0, Some(5), "глава 5").is_err());
        assert!(verify_chapter(&rows, 73, Some(5), "глава 5").is_ok());
        assert!(verify_chapter(&rows, 74, Some(5), "глава 5").is_err());
        assert!(verify_chapter(&rows, 73, Some(6), "глава 6").is_err());
        let mut duplicate = rows.clone();
        duplicate
            .push(json!({"rulate_chapter_id":74,"chapter_number":5,"chapter_title":"Глава 5"}));
        assert!(verify_chapter(&duplicate, 73, Some(5), "глава 5").is_err());
        assert!(verify_chapter(&rows, 0, Some(6), "глава 6").is_ok());
    }
}
