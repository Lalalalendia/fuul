//! Queue-bound preparation. Never select a later book or skip an earlier gap.
use fuul_storage_core::{
    project_store::{automation_queue, workspace_exchange::Scope, ProjectStore},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct QueueApproval {
    run: i64,
    expected: String,
}

fn select(review: &Value, scope: Scope, approval: &QueueApproval) -> Result<Vec<i64>> {
    if approval.run <= 0
        || review["fingerprint"] != approval.expected
        || review["request"]["account"] != scope.account
    {
        return Err("source queue review changed".into());
    }
    let book = review["books"]
        .as_array()
        .ok_or("missing source queue review")?
        .iter()
        .find(|row| row["phase"] != "complete")
        .ok_or("queue has no unfinished books")?;
    if book["project"] != scope.project
        || book["source"] != scope.source
        || !matches!(book["phase"].as_str(), Some("source_scan" | "source_parse"))
    {
        return Err("only the first unfinished queue book may collect missing sources".into());
    }
    let indexes = serde_json::from_value::<Vec<i64>>(book["missing_source"].clone())?;
    if indexes.is_empty()
        || indexes.len() > 32
        || indexes.iter().any(|i| *i <= 0)
        || indexes.windows(2).any(|w| w[0] >= w[1])
    {
        return Err("invalid missing queue source range".into());
    }
    Ok(indexes)
}

pub(super) fn read(root: &Path, scope: Scope, approval: &QueueApproval) -> Result<Vec<i64>> {
    let status = automation_queue::read_status(&root.join("projects.sqlite3"), scope.account)?;
    if !status["recovery"].is_null() {
        return Err("resolve the retained Gemini batch before queue collection".into());
    }
    let active = &status["active"];
    if active["id"] != approval.run {
        return Err("active source queue changed".into());
    }
    select(&active["review"], scope, approval)
}

pub(super) fn locked(
    root: &Path,
    store: &ProjectStore,
    scope: Scope,
    approval: &QueueApproval,
) -> Result<Vec<i64>> {
    automation_queue::require_no_retained_batch(&root.join("projects.sqlite3"))?;
    let (_, review) =
        automation_queue::resume(store, scope.account, approval.run, &approval.expected)?;
    select(&review, scope, approval)
}

pub(super) fn restrict(
    review: &mut Value,
    authorized: &[i64],
    approval: &QueueApproval,
) -> Result<()> {
    let missing = review["missing"]
        .as_array()
        .ok_or("missing public catalog selection")?;
    // The existing collector appends only absent rows. A pre-existing empty
    // row or an unavailable index stops the ordered prefix, not just that row.
    let count = authorized
        .iter()
        .take_while(|i| missing.contains(&json!(i)))
        .count();
    review["missing"] = json!(&authorized[..count]);
    review["blocked"] = json!(&authorized[count..]);
    review["queue"] = json!({"run":approval.run,"expected":approval.expected});
    Ok(())
}

pub(super) fn record(
    store: &mut ProjectStore,
    scope: Scope,
    approval: &QueueApproval,
    result: &Value,
    complete: bool,
) -> Result<()> {
    let rows = result["inserted"]
        .as_array()
        .ok_or("missing source collection receipt")?;
    let last = rows
        .last()
        .and_then(Value::as_i64)
        .ok_or("missing source index")?;
    let stage = if complete {
        "source_collected"
    } else {
        "source_partial"
    };
    store.update_automation_run(
        approval.run,
        &json!({"status":"paused","current_project_id":scope.project,
            "current_stage":stage,"current_chapter":last,
            "last_error":if complete { "" } else { "Source requires renewed review" }}),
    )?;
    store.append_automation_event(
        approval.run,
        scope.project,
        stage,
        last,
        "info",
        &format!("Confirmed new source chapters: {}", rows.len()),
    )?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{restrict, select, QueueApproval};
    use fuul_storage_core::project_store::workspace_exchange::Scope;
    use serde_json::json;

    #[test]
    fn exact_first_unfinished_book_and_ordered_prefix() {
        let approval = QueueApproval {
            run: 4,
            expected: "hash".into(),
        };
        let scope = Scope {
            account: 1,
            project: 2,
            source: 3,
        };
        let mut review = json!({"fingerprint":"hash","request":{"account":1},"books":[
            {"project":8,"source":9,"phase":"complete","missing_source":[]},
            {"project":2,"source":3,"phase":"source_parse","missing_source":[5,7,9]},
            {"project":6,"source":7,"phase":"source_scan","missing_source":[1]}]});
        assert_eq!(select(&review, scope, &approval).unwrap(), vec![5, 7, 9]);
        let mut catalog = json!({"missing":[1,5,9,10]});
        restrict(&mut catalog, &[5, 7, 9], &approval).unwrap();
        assert_eq!(catalog["missing"], json!([5]));
        assert_eq!(catalog["blocked"], json!([7, 9]));
        let foreign = Scope {
            project: 6,
            source: 7,
            ..scope
        };
        assert!(select(&review, foreign, &approval).is_err());
        review["books"][0]["phase"] = json!("translation");
        assert!(select(&review, scope, &approval).is_err());
        review["books"][0]["phase"] = json!("complete");
        review["fingerprint"] = json!("changed");
        assert!(select(&review, scope, &approval).is_err());
    }
}
