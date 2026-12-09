//! Local settlement of a paid split leaf and subsequent bounded debt rounds.
//! One leaf at a time; never resend an already persisted provider result.
use super::{
    leaf,
    tree::{next, transition, PlanInput},
};
use crate::{
    book_text::Result,
    chapter_context::{field, list, sha},
    chapter_pipeline, primary_debts, translation_coverage,
};
use serde_json::{json, Value};

fn rows<'a>(node: &Value, debts: &'a [Value]) -> Vec<&'a Value> {
    debts
        .iter()
        .filter(|row| row["job_id"] == node["job_id"])
        .collect()
}

fn unapplied(node: &Value, rows: &[&Value]) -> Result<Vec<Value>> {
    let applied = list(&node["_fuul_applied_debts"]);
    if applied.iter().any(|id| {
        !rows
            .iter()
            .any(|row| row["debt_id"] == *id && row["status"] == "completed")
    }) {
        return Err("split leaf applied debt history mismatch".into());
    }
    Ok(rows
        .iter()
        .filter(|row| !applied.contains(&row["debt_id"]))
        .map(|row| row["result"].clone())
        .collect())
}

fn repeated(jobs: &[Value], rows: &[&Value]) -> bool {
    jobs.iter().any(|job| {
        job["debt_kind"] == "completeness"
            && rows.iter().any(|row| {
                row["kind"] == "completeness"
                    && row["payload"]["atom_ids"] == job["payload"]["atom_ids"]
            })
    })
}

pub fn settle(
    input: PlanInput<'_>,
    checkpoint: &Value,
    debts: &[Value],
    parent: &str,
) -> Result<Value> {
    let node = next(input, checkpoint)?.ok_or("no split leaf to settle")?;
    if !matches!(node["kind"].as_str(), Some("paid_leaf" | "deferred_leaf")) {
        return Err("split leaf has no paid coverage".into());
    }
    let rows = rows(&node, debts);
    if rows.iter().any(|row| row["status"] == "failed") {
        return Ok(json!({"status":"RECOVERY_EXHAUSTED","reason":"terminal_split_leaf_debt"}));
    }
    if rows.iter().any(|row| row["status"] != "completed") {
        return Ok(json!({"status":"WAITING_DEBT"}));
    }
    if node["kind"] == "paid_leaf" && !rows.is_empty() {
        return Err("unexpected debts for newly paid leaf".into());
    }
    let prior = &node["_fuul_coverage"];
    let coverage = leaf::checked(&node, prior, input.chapter)?;
    let repairs = unapplied(&node, &rows)?;
    let coverage = translation_coverage::apply_checked_repairs(&coverage, &repairs)?;
    let updated = translation_coverage::checkpoint(&coverage);
    let source = field(&node, "source_html");
    let job = field(&node, "job_id");
    let result = chapter_pipeline::finish_planned(
        &source,
        input.chapter,
        &job,
        &sha(&source),
        &updated,
        0,
        input.document,
        &[],
    )?;
    let pending = leaf::pending_shape(&node)?;
    if result["status"] == "READY_FOR_REVIEW" {
        let complete = leaf::complete(&pending, &updated, input.chapter, input.document)?;
        return Ok(
            json!({"status":"SPLIT_PENDING","checkpoint":transition(input,checkpoint,&node,&complete)?,"jobs":[]}),
        );
    }
    defer(input, checkpoint, &node, &result, &rows, parent)
}

fn defer(
    input: PlanInput<'_>,
    checkpoint: &Value,
    node: &Value,
    result: &Value,
    rows: &[&Value],
    parent: &str,
) -> Result<Value> {
    let namespace = format!("{parent}\0split-round:{}", rows.len());
    let jobs = match primary_debts::materialize(&namespace, input.chapter, result) {
        Ok(jobs) if !jobs.is_empty() => jobs,
        _ => return Ok(json!({"status":"NEEDS_RECOVERY_PLANNER"})),
    };
    if repeated(&jobs, rows)
        || !rows.is_empty()
            && node["_fuul_coverage"]["segments"] == result["checkpoint"]["segments"]
    {
        return Ok(
            json!({"status":"RECOVERY_EXHAUSTED","reason":"repeated_or_unchanged_split_scope"}),
        );
    }
    let mut replacement = node.clone();
    replacement["kind"] = json!("deferred_leaf");
    replacement["coverage"] = result["checkpoint"].clone();
    replacement["_fuul_coverage"] = result["checkpoint"].clone();
    replacement["_fuul_applied_debts"] = json!(rows
        .iter()
        .map(|row| row["debt_id"].clone())
        .collect::<Vec<_>>());
    Ok(
        json!({"status":"DEFERRED","checkpoint":transition(input,checkpoint,node,&replacement)?,"jobs":jobs}),
    )
}
