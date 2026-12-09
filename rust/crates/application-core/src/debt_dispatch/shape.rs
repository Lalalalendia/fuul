//! Original worker's conservative model budget and MAX_TOKENS feedback.
use crate::{
    policy::integer,
    types::{Error, Result},
};
use fuul_source_core::debt_prompt;
use serde_json::{json, Value};

pub(super) fn budget(model: &Value) -> Value {
    let context = integer(&model["context_length"]);
    let output = integer(&model["max_output_tokens"]);
    let source = if context <= 0 {
        12000
    } else {
        (context / 6).clamp(4000, 24000)
    };
    let target = if output <= 0 {
        18000
    } else {
        output.saturating_mul(3).clamp(4000, 48000)
    };
    json!({"max_jobs":24,"max_source_chars":source,"max_expected_output_chars":target,
        "soft_target_source_chars":(source as f64 * 0.7) as i64,"max_atoms":80})
}

pub(super) fn after_truncation(base: &Value, rows: &[Value]) -> Value {
    let attempts = rows
        .iter()
        .filter(|row| {
            row["debt_kind"] == "alignment"
                && row["error"]
                    .as_str()
                    .unwrap_or("")
                    .to_uppercase()
                    .contains("MAX_TOKENS")
        })
        .map(|row| row["attempts"].as_i64().unwrap_or(0).clamp(1, 4))
        .max();
    let Some(attempts) = attempts else {
        return base.clone();
    };
    let factor = 1_i64 << attempts;
    let mut result = base.clone();
    for field in [
        "max_jobs",
        "max_source_chars",
        "max_expected_output_chars",
        "soft_target_source_chars",
        "max_atoms",
    ] {
        let value = base[field].as_i64().unwrap_or(0);
        result[field] = json!(if field == "max_atoms" && value <= 0 {
            0
        } else {
            (value / factor).max(1)
        });
    }
    result
}

pub(super) fn ids(pack: &Value) -> Vec<String> {
    pack["items"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|item| item["work_id"].as_str().map(str::to_owned))
        .collect()
}

pub(super) fn settings(base: &Value, pack: &Value, glossary: &str, style: &str) -> Result<Value> {
    let prompt =
        debt_prompt::build(pack, glossary, style).map_err(|_| Error::InvalidConfiguration)?;
    let mut settings = base.clone();
    settings["prompt"] = json!(prompt);
    settings["stream"] = json!(false);
    settings["allow_incomplete"] = json!(false);
    settings["_fuul_model_output_limit"] = json!(true);
    Ok(settings)
}
