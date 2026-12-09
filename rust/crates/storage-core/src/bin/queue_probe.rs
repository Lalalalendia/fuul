//! Offline snapshot interoperability adapter. No live application data.
use fuul_storage_core::{
    queue::{Queue, Requeue},
    Result,
};
use serde_json::{json, Value};
use std::path::Path;

fn text<'a>(input: &'a Value, field: &str) -> &'a str {
    input[field].as_str().unwrap_or("")
}

fn main() -> Result<()> {
    let input: Value = serde_json::from_str(&std::io::read_to_string(std::io::stdin())?)?;
    let signature = text(&input, "signature");
    let queue = Queue::restore_snapshot(Path::new(text(&input, "input")), signature, 100.0)?;
    let task = queue.claim("new-worker")?.ok_or("missing test task")?;
    let replacement = input["replacement"].clone();
    let changed = queue.requeue(
        &task.task_id,
        "new-worker",
        Requeue::Retry,
        Some(&replacement),
        Some("VALIDATION"),
        101.0,
    )?;
    let retry = queue.claim("new-worker")?.ok_or("missing retry task")?;
    let stale = queue.complete(&retry.task_id, "old-worker", Some(("wrong", "gemini")))?;
    let done = queue.complete(&retry.task_id, "new-worker", Some(("translated", "gemini")))?;
    queue.save_snapshot(
        Path::new(text(&input, "output")),
        text(&input, "epub"),
        signature,
    )?;
    println!(
        "{}",
        json!({"claimed":task.task_id,"cost":task.request_cost,"changed":changed,
        "retry":retry.task_id,"stale":stale,"done":done,"history":queue.history(&task.task_id)?})
    );
    Ok(())
}
