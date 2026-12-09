//! Queue-owned parent, canonical source-unit preflight, local transition
//! and final project registration through the accepted publication path.
use super::SplitChapter;
use crate::{chapter_primary::scope::Owned,types::{Error,Result}};
use fuul_source_core::chapter_split::{self,Scope};
use fuul_storage_core::{epub_project::ProjectChapter,quality_store::QualityStore,queue::Queue};
use serde_json::{json,Value};

pub(super) fn load(owned: &Owned, input: &SplitChapter<'_>) -> Result<(Scope,Value)> {
    let prior = &owned.view.payload()[3]["recovery_checkpoint"];
    let mut store = QualityStore::open(input.primary.publication.project).map_err(|_| Error::Storage)?;
    let snapshot = store.register_source(&owned.chapter,&owned.source,input.primary.publication.now).map_err(|_| Error::Storage)?;
    let scope = if owned.saved() {
        if prior["mode"] != "split_v2" {return Err(Error::InvalidConfiguration);}
        Scope::from_checkpoint(&owned.source,&owned.chapter,&snapshot.document_id,&snapshot.units,prior)
    } else {
        if !(1..=80).contains(&input.soft_target) || input.log_prefix.is_empty()
            || !owned.view.debts().is_empty() || !owned.view.payload()[3]["partial_translation"].is_null()
        {
            return Err(Error::InvalidConfiguration);
        }
        Scope::new(&owned.source,&owned.chapter,&snapshot.document_id,&snapshot.units,input.log_prefix,input.soft_target)
    }.map_err(|_| Error::InvalidConfiguration)?;
    let mut checkpoint = if owned.saved() {
        chapter_split::restore(scope.input(),prior)
    } else {
        chapter_split::build(scope.input())
    }.map_err(|_| Error::InvalidConfiguration)?;
    checkpoint["source_hash"] = json!(owned.hash);
    Ok((scope,checkpoint))
}

pub(super) fn check_leaf(prepared: &Value, node: &Value, scope: &Scope) -> Result<()> {
    let atoms = prepared["atoms"].as_array().ok_or(Error::InvalidConfiguration)?;
    let ids = node["source_unit_ids"].as_array().ok_or(Error::InvalidConfiguration)?;
    if atoms.is_empty() || atoms.len() != ids.len() || atoms.len() > scope.input().soft_target
        || prepared["cleaned_source"] != node["source_html"]
    {
        return Err(Error::InvalidEnvelope);
    }
    Ok(())
}

pub(super) fn stage(queue: &Queue, owned: &Owned, checkpoint: &Value, jobs: &[Value], now: f64, status: &str) -> Result<Value> {
    let saved = queue.stage_split(&owned.view,checkpoint,jobs,now).map_err(|_| Error::Storage)?;
    Ok(json!({"status":if saved {status} else {"STALE_OWNER"},"debt_count":jobs.len()}))
}

pub(super) fn settle(queue: &Queue, owned: &Owned, result: &Value, now: f64) -> Result<Value> {
    let status = result["status"].as_str().ok_or(Error::InvalidConfiguration)?;
    if !matches!(status,"SPLIT_PENDING" | "DEFERRED") {
        return Ok(result.clone());
    }
    let jobs = result["jobs"].as_array().ok_or(Error::InvalidConfiguration)?;
    stage(queue,owned,&result["checkpoint"],jobs,now,status)
}

pub(super) fn publish(queue: &Queue, owned: &Owned, input: &SplitChapter<'_>, scope: &Scope, checkpoint: &Value) -> Result<Value> {
    let mut review = scope.review(&owned.source,checkpoint).map_err(|_| Error::InvalidConfiguration)?
        .ok_or(Error::InvalidConfiguration)?;
    let epub = owned.view.payload()[1].as_str().ok_or(Error::InvalidConfiguration)?;
    review["task_id"] = json!(owned.view.parent());
    review["source_hash"] = json!(owned.hash);
    review["chapter_path"] = json!(owned.chapter);
    review["epub_path"] = json!(epub);
    review["status"] = json!("READY_FOR_REVIEW");
    let p = &input.primary.publication;
    queue.publish_finalization(&owned.view,ProjectChapter {
        project:p.project,output_directory:p.output_directory,epub,chapter:&owned.chapter,
        suffix:p.suffix,provider:p.provider,source:&owned.source,review:&review,overwrite:p.overwrite,now:p.now,
    }).map(|result| result.unwrap_or_else(|| json!({"status":"STALE_OWNER"}))).map_err(|_| Error::Storage)
}
