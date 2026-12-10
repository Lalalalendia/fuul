use super::super::shape::WorkerStep;
use crate::{
    chapter_primary::BatchChapter,
    session::KeyLease,
    types::{Error, Result},
};
use fuul_storage_core::{
    epub_project::BatchPublication,
    queue::{Finalization, Queue},
};
use serde_json::{json, Value};
use std::collections::HashSet;

fn batch_ids(owned: &Finalization, ids: &[String]) -> Result<()> {
    let count = owned.payload()[2]
        .as_array()
        .ok_or(Error::InvalidConfiguration)?
        .len();
    let distinct = ids.iter().map(String::as_str).collect::<HashSet<_>>();
    if count == 0
        || count != ids.len()
        || distinct.len() != count
        || distinct.contains("")
        || distinct.contains(owned.parent())
    {
        return Err(Error::InvalidConfiguration);
    }
    Ok(())
}

pub(super) async fn batch(
    lease: &KeyLease<'_>,
    queue: &Queue,
    owned: &Finalization,
    input: WorkerStep<'_>,
    observer: &mut (dyn FnMut(Value) + Send),
) -> Result<Value> {
    batch_ids(owned, input.completed_ids)?;
    let p = &input.primary.publication;
    if owned.payload()[3]["recovery_checkpoint"]["mode"] == "batch_html_v1" {
        return queue
            .publish_paid_batch(
                owned,
                BatchPublication {
                    project: p.project,
                    output_directory: p.output_directory,
                    suffix: p.suffix,
                    provider: p.provider,
                    overwrite: p.overwrite,
                    now: p.now,
                    completed_ids: input.completed_ids,
                },
                input.context,
            )
            .map_err(|_| Error::Storage)
            .map(|r| r.unwrap_or_else(|| json!({"status":"STALE_OWNER"})));
    }
    lease
        .process_batch_chapters_scoped(
            queue,
            BatchChapter {
                task_id: p.local.parent,
                worker: p.local.worker,
                request: input.primary.request,
                custom_prompt: input.primary.custom_prompt,
                glossary_context: input.primary.glossary_context,
            },
            input.context,
            observer,
        )
        .await
}
