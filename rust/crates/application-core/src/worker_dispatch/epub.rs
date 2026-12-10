//! Route already-owned project tasks to accepted one-step processors.
use super::{shape::WorkerStep, strategy::Kind};
use crate::{
    chapter_primary::{emergency::EmergencyChapter, split::SplitChapter, BatchChapter},
    session::KeyLease,
    targeted_repair::continuation::RepairTask,
    types::{Error, Result},
};
use fuul_storage_core::{
    epub_project::{repair::RepairPublication, BatchPublication},
    queue::{Finalization, Queue},
};
use serde_json::{json, Value};
use std::collections::HashSet;

fn batch_ids(owned: &Finalization, ids: &[String]) -> Result<()> {
    let count = owned.payload()[2].as_array().ok_or(Error::InvalidConfiguration)?.len();
    let distinct = ids.iter().map(String::as_str).collect::<HashSet<_>>();
    if count == 0 || count != ids.len() || distinct.len() != count
        || distinct.contains("") || distinct.contains(owned.parent())
    {
        return Err(Error::InvalidConfiguration);
    }
    Ok(())
}

async fn batch(
    lease: &KeyLease<'_>,
    queue: &Queue,
    owned: &Finalization,
    input: WorkerStep<'_>,
    observer: &mut (dyn FnMut(Value) + Send),
) -> Result<Value> {
    batch_ids(owned,input.completed_ids)?;
    let p = &input.primary.publication;
    if owned.payload()[3]["recovery_checkpoint"]["mode"] == "batch_html_v1" {
        return queue.publish_paid_batch(owned,BatchPublication {
            project:p.project,output_directory:p.output_directory,suffix:p.suffix,
            provider:p.provider,overwrite:p.overwrite,now:p.now,completed_ids:input.completed_ids,
        },input.context).map_err(|_|Error::Storage)
            .map(|r|r.unwrap_or_else(||json!({"status":"STALE_OWNER"})));
    }
    lease.process_batch_chapters_scoped(queue,BatchChapter {
        task_id:p.local.parent,worker:p.local.worker,request:input.primary.request,
        custom_prompt:input.primary.custom_prompt,glossary_context:input.primary.glossary_context,
    },input.context,observer).await
}

async fn single(
    lease: &KeyLease<'_>,
    queue: &Queue,
    owned: &Finalization,
    input: WorkerStep<'_>,
    observer: &mut (dyn FnMut(Value) + Send),
) -> Result<Value> {
    let checkpoint = &owned.payload()[3]["recovery_checkpoint"];
    let split = if checkpoint["mode"] == "split_v2" {
        Some(input.split.unwrap_or((1,"resume")))
    } else if checkpoint.is_null() {
        input.split
    } else {
        None
    };
    if let Some((soft_target,log_prefix))=split {
        lease.process_split_chapter(queue,SplitChapter {
            primary:input.primary,soft_target,log_prefix,
        },observer).await
    } else {
        lease.process_primary_chapter(queue,input.primary,observer).await
    }
}

async fn verify(
    lease: &KeyLease<'_>,
    queue: &Queue,
    owned: &Finalization,
    input: WorkerStep<'_>,
    observer: &mut (dyn FnMut(Value) + Send),
) -> Result<Value> {
    let candidate = owned.payload()[1].as_i64().filter(|v|*v>0).ok_or(Error::InvalidConfiguration)?;
    let p = &input.primary.publication;
    lease.process_repair_task(queue,RepairTask {
        task_id:p.local.parent,worker:p.local.worker,request:input.primary.request,
        target:RepairPublication {
            project:p.project,output_directory:p.output_directory,epub:input.epub,
            candidate_id:candidate,now:p.now,
        },
    },input.context,observer).await
}

pub(super) async fn run(
    lease: &KeyLease<'_>,
    queue: &Queue,
    owned: &Finalization,
    kind: Kind,
    input: WorkerStep<'_>,
    observer: &mut (dyn FnMut(Value) + Send),
) -> Result<Value> {
    match kind {
        Kind::Single => single(lease,queue,owned,input,observer).await,
        Kind::Batch => batch(lease,queue,owned,input,observer).await,
        Kind::Chunk => {
            let p = &input.primary.publication;
            lease.process_emergency_chapter(queue,EmergencyChapter {
                task_id:p.local.parent,worker:p.local.worker,request:input.primary.request,
                custom_prompt:input.primary.custom_prompt,glossary_context:input.primary.glossary_context,
                glossary:p.local.glossary,now:p.now,
            },observer).await
        }
        Kind::Verify => verify(lease,queue,owned,input,observer).await,
        _ => Err(Error::InvalidConfiguration),
    }
}
