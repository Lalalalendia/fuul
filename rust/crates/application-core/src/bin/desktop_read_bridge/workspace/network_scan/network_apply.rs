//! A fresh plan is validated against the current local catalog before opening Chrome.
use fuul_application_core::{
    browser_runtime::WebDriver, linked_network_apply, linked_network_browser,
};
use fuul_storage_core::{project_store::linked_network, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    thread,
    time::Duration,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Reviewed {
    book_id: i64,
    observed: Vec<i64>,
    proposed: Vec<i64>,
}

pub(super) fn validate(
    db: &Path,
    site: &str,
    scope: i64,
    selected: &BTreeSet<i64>,
    reviewed: Vec<Reviewed>,
) -> Result<BTreeMap<i64, Reviewed>> {
    if reviewed.len() != selected.len() {
        return Err("reviewed network selection changed".into());
    }
    let mut rows = BTreeMap::new();
    for mut row in reviewed {
        row.observed.sort_unstable();
        row.proposed.sort_unstable();
        if !selected.contains(&row.book_id) || rows.insert(row.book_id, row).is_some() {
            return Err("invalid reviewed network book".into());
        }
    }
    let observations = rows
        .iter()
        .map(|(&id, row)| (id, row.observed.clone()))
        .collect();
    let plan = linked_network::preview_observed(db, site, scope, &observations, "review")?;
    compare_plan(&rows, &plan)?;
    Ok(rows)
}

fn compare_plan(rows: &BTreeMap<i64, Reviewed>, plan: &Value) -> Result<()> {
    let books = plan["books"].as_array().ok_or("missing network plan")?;
    let mut matched = BTreeSet::new();
    for row in books {
        let id = row["book_id"].as_i64().ok_or("missing planned book")?;
        let reviewed = rows.get(&id).ok_or("unreviewed book")?;
        if !matched.insert(id)
            || row["proposed"] != json!(reviewed.proposed)
            || row["observed"] != json!(reviewed.observed)
        {
            return Err("network rows differ from the reviewed plan".into());
        }
    }
    if matched.len() != rows.len() {
        return Err("incomplete reviewed network plan".into());
    }
    Ok(())
}

pub(super) fn execute(
    page: &WebDriver,
    db: &Path,
    site: &str,
    scope: i64,
    binding: (i64, i64),
    reviewed: BTreeMap<i64, Reviewed>,
    stop: &dyn Fn() -> bool,
) -> Result<Value> {
    let total: usize = reviewed.values().map(|row| row.proposed.len()).sum();
    let mut confirmed = 0;
    let mut checked = 0;
    let mut current = 0;
    let mut observations = BTreeMap::new();
    let result = (|| -> Result<()> {
        for (source, row) in reviewed {
            current = source;
            if stop() || linked_network::browser_binding(db, site, scope)? != binding {
                return Err("network application cancelled or account changed".into());
            }
            let mut actual = linked_network_browser::read(page, site, binding.1, source, stop)?;
            if actual != row.observed {
                return Err("related-book rows changed since review; scan again".into());
            }
            for target in row.proposed {
                if stop() || linked_network::browser_binding(db, site, scope)? != binding {
                    return Err("network application cancelled or account changed".into());
                }
                actual = linked_network_apply::add_checked(
                    page, site, binding.1, source, target, &actual, stop,
                )?;
                confirmed += 1;
                eprintln!("NETWORK_APPLY_PROGRESS {confirmed}/{total}");
                thread::sleep(Duration::from_millis(500));
            }
            observations.insert(source, actual);
            checked += 1;
            thread::sleep(Duration::from_millis(500));
        }
        Ok(())
    })();
    let (status, error) = match result {
        Ok(()) => ("VERIFIED", String::new()),
        Err(error) => ("REVIEW_REQUIRED", error.to_string()),
    };
    let final_plan = if status == "VERIFIED" {
        linked_network::preview_observed(db, site, scope, &observations, "after").ok()
    } else {
        None
    };
    Ok(json!({
        "mode":"NETWORK_APPLICATION",
        "site":site,"scope":scope,"status":status,
        "confirmed":confirmed,"planned":total,"checked":checked,"current_book":current,
        "error":error,"removals":0,"final_plan":final_plan,
        "rescan_required":true
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_exact_reviewed_rows_and_additions_are_admitted() {
        let rows = BTreeMap::from([
            (
                10,
                Reviewed {
                    book_id: 10,
                    observed: vec![-5, 20, 20],
                    proposed: vec![30],
                },
            ),
            (
                30,
                Reviewed {
                    book_id: 30,
                    observed: vec![],
                    proposed: vec![10],
                },
            ),
        ]);
        let original = json!({"books":[
            {"book_id":10,"observed":[-5,20,20],"proposed":[30]},
            {"book_id":30,"observed":[],"proposed":[10]}
        ]});
        assert!(compare_plan(&rows, &original).is_ok());
        let mut changed = original.clone();
        changed["books"][0]["proposed"] = json!([99]);
        assert!(compare_plan(&rows, &changed).is_err());
        let mut changed = original.clone();
        changed["books"][0]["observed"] = json!([-5, 20]);
        assert!(compare_plan(&rows, &changed).is_err());
        let mut changed = original.clone();
        changed["books"] = json!([original["books"][0]]);
        assert!(compare_plan(&rows, &changed).is_err());
        changed["books"] = json!([original["books"][0], original["books"][0]]);
        assert!(compare_plan(&rows, &changed).is_err());
    }
}
