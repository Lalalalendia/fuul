//! Inert proposal only; the live manifest loader rejects its consent.
use fuul_application_core::{
    database_translation::review::review_chapter,
    desktop_key_review::{plan_batch, snapshot_disposable, BatchRequest},
};
use fuul_storage_core::{project_store::fixture_write::ChapterIdentity, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Input {
    selection: BatchRequest,
    stream: bool,
    temperature_override: Option<f64>,
    custom_prompt: String,
}

fn request_settings(input: &Input) -> Result<Value> {
    if input.custom_prompt.trim().is_empty() || input.custom_prompt.len() > 32768 {
        return Err("invalid batch draft prompt".into());
    }
    let mut request = json!({"stream":input.stream});
    if let Some(value) = input.temperature_override {
        if !value.is_finite() || !(0.0..=2.0).contains(&value) {
            return Err("invalid batch draft temperature".into());
        }
        request["temperature_override"] = json!(value);
    }
    Ok(request)
}

pub(super) fn build(root: &Path, scope: [i64; 3], input: Input) -> Result<Value> {
    let request = request_settings(&input)?;
    let plan = plan_batch(&input.selection, &snapshot_disposable(root)?)?;
    let [account, project, source] = scope;
    let mut details = Vec::new();
    let mut chapters = Vec::new();
    for &chapter in &input.selection.chapters {
        let row = review_chapter(
            root,
            ChapterIdentity {
                account,
                project,
                source,
                chapter,
            },
        )?;
        chapters.push(json!({
            "chapter_index":chapter,"source_hash":row["source_hash"],
            "xhtml_sha256":row["xhtml_sha256"],"glossary_sha256":row["glossary_sha256"],
            "database_revision":row["database_revision"]
        }));
        details.push(row);
    }
    let complete = plan["assigned"].as_u64() == Some(chapters.len() as u64)
        && plan["excluded"].as_array().is_some_and(Vec::is_empty);
    if !complete {
        return Ok(json!({
            "status":"LOCAL_BATCH_DRAFT_BLOCKED","production_authority":false,
            "reservation":false,"plan":plan,"chapter_details":details
        }));
    }
    let draft = json!({
        "consent":"NOT_APPROVED_FOR_SEND","account":account,"project":project,"source":source,
        "model_id":input.selection.model_id,"selected_keys":input.selection.selected_keys,
        "workers":input.selection.max_workers,"request":request,"proxy":{"enabled":false},
        "custom_prompt":input.custom_prompt,"chapters":chapters,"reviewed_waves":plan["waves"]
    });
    let draft_json = serde_json::to_string(&draft)?;
    let sha256 = format!("{:x}", Sha256::digest(draft_json.as_bytes()));
    Ok(json!({
        "status":"LOCAL_BATCH_DRAFT_REVIEW","production_authority":false,
        "reservation":false,"draft_json":draft_json,"draft_sha256":sha256,
        "plan":plan,"chapter_details":details
    }))
}
