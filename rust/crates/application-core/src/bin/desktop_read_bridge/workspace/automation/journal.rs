//! Checkpoints are derived from actual publication receipts, not from UI progress.
use fuul_storage_core::{
    project_store::{automation_queue::BookSelection, ProjectStore},
    Result,
};
use serde_json::{json, Value};

pub(super) fn checkpoint(
    store: &mut ProjectStore,
    run: i64,
    project: i64,
    stage: &str,
    status: &str,
    chapter: i64,
) -> Result<()> {
    store.update_automation_run(
        run,
        &json!({
            "status":status,"current_project_id":project,"current_stage":stage,
            "current_chapter":chapter,"last_error":""
        }),
    )?;
    store.append_automation_event(run, project, stage, chapter, "info", stage)?;
    Ok(())
}

pub(super) fn advance(
    store: &mut ProjectStore,
    book: &BookSelection,
    summary: &Value,
) -> Result<i64> {
    let previous = store.automation_state(book.project)?["last_auto_chapter_index"]
        .as_i64()
        .unwrap_or(0);
    // An explicitly selected later range must not silently skip an earlier gap.
    if book.first > previous.saturating_add(1) {
        return Ok(previous);
    }
    let rows = summary["confirmed"]
        .as_array()
        .ok_or("missing receipt projection")?;
    let mut cursor = book.first - 1;
    let mut remote = 0;
    for row in rows {
        if row["index"].as_i64() != Some(cursor + 1) {
            break;
        }
        cursor += 1;
        remote = row["remote"]
            .as_i64()
            .filter(|id| *id > 0)
            .ok_or("invalid receipt")?;
    }
    if cursor > previous {
        store.automation_cursor(book.project, cursor, remote)?;
    }
    Ok(previous.max(cursor))
}
