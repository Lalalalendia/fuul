//! Rebuild the verified repair locally and register the deterministic result.
use super::super::{
    guard, missing,
    recovery::{prepare_missing, RecoveryScope},
};
use super::contract::intent;
use crate::{chapter_publish::publish_deferred_chapter, database_translation::DatabaseChapterJob};
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, Result};
use serde_json::Value;
use std::path::Path;

pub fn finish_missing(
    root: &Path,
    writer: &FixtureWriteSession,
    scope: RecoveryScope<'_>,
    selected_keys: &[String],
    now: f64,
) -> Result<(DatabaseChapterJob, Value)> {
    let prepared = prepare_missing(root, writer, &scope, now)?;
    let pack = prepared.require_pack()?;
    let workspace = prepared.job.workspace();
    let record = guard::read_optional(&workspace.join("repair_intent.json"))?
        .ok_or("no approved repair intent")?;
    let key = record["key_sha256"]
        .as_str()
        .ok_or("missing approved repair key")?;
    if !selected_keys.iter().any(|selected| selected == key)
        || record != intent(&prepared, &scope, key)?
    {
        return Err("repair intent no longer matches approved scope".into());
    }
    let response = guard::read_bounded(&workspace.join("repair_response.json"), 1024 * 1024)?
        .ok_or("HOLD: no retained repair response")?;
    if response["intent"] != record || response["complete"] != true {
        return Err("HOLD: repair response is incomplete or does not match intent".into());
    }
    let mut input = prepared.job.publication_input(&prepared.glossary.rows, now);
    let preview = missing::preview(
        prepared.job.queue(),
        input.local,
        pack,
        &response["reply"],
        now,
    )?;
    input.local.document = preview["document_id"]
        .as_str()
        .ok_or("missing repair document")?;
    let result = publish_deferred_chapter(prepared.job.queue(), input)?;
    prepared.job.verify_completed(&result)?;
    prepared.job.save_checkpoint()?;
    guard::write_once(&workspace.join("repair_outcome.json"), &result)?;
    Ok((prepared.job, result))
}
