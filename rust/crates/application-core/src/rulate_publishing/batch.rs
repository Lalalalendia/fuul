//! One shared sequential queue for live and recorded Rulate page adapters.
use super::{
    browser::RulatePage,
    runner::{publish, PublishClock, PublishPolicy},
    sync::read_toc,
    upload,
};
use fuul_storage_core::{
    project_store::{publishing::PublicationPlan, ProjectStore},
    Result,
};
use serde_json::{json, Value};
use std::collections::BTreeSet;

pub(super) fn verify_toc(store: &ProjectStore, plan: &PublicationPlan, toc: &Value) -> Result<()> {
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

/// The caller owns consent, the write lease and the page lifetime.
/// Every completed chapter is followed by a durable receipt and progress.
pub fn publish_batch(
    store: &mut ProjectStore,
    plan: PublicationPlan,
    policy: PublishPolicy,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    now: chrono::NaiveDateTime,
    mut progress: impl FnMut(usize, usize) -> Result<()>,
) -> Result<Value> {
    if plan.items.is_empty() || policy.spread_seconds != 0.0 {
        return Err("invalid sequential batch plan or unsupported spread".into());
    }
    let total = plan.items.len();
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
        let preflight = read_toc(page, clock, &scope, now)
            .and_then(|toc| verify_toc(store, &one, &toc))
            .and_then(|()| {
                let item = &one.items[0];
                if item.remote_id > 0 {
                    upload::guard_retained(page, &one.target, item.remote_id, &item.html)?;
                }
                Ok(())
            });
        if let Err(error) = preflight {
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
        let receipt = publish(store, page, clock, &one, policy)?;
        let published = receipt["published"].as_u64() == Some(1);
        results.push(receipt);
        if !published {
            status = if clock.stopped() {
                "STOPPED"
            } else {
                "REVIEW_REQUIRED"
            };
            break;
        }
        saved += 1;
        progress(saved, total)?;
        if saved < total && !clock.wait(policy.delay_seconds) {
            status = "STOPPED";
            break;
        }
    }
    Ok(json!({"status":status,"published":saved,"selected":total,"results":results}))
}

#[cfg(test)]
mod tests {
    use super::*;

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
