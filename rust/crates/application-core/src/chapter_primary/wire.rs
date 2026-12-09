use crate::types::{Error, Result};
use fuul_source_core::translation_prompt;
use serde_json::{json, Value};

pub(super) fn settings(
    base: &Value,
    prepared: &Value,
    job: &str,
    custom: &str,
    glossary: &str,
) -> Result<Value> {
    let atoms = prepared["atoms"]
        .as_array()
        .ok_or(Error::InvalidConfiguration)?;
    let prompt = translation_prompt::coverage_prompt(atoms, job, custom, glossary)
        .map_err(|_| Error::InvalidConfiguration)?;
    let mut settings = base.clone();
    settings["prompt"] = json!(prompt);
    settings["system_instruction"] = Value::Null;
    settings["allow_incomplete"] = json!(false);
    settings["max_output_tokens"] = Value::Null;
    settings["_fuul_model_output_limit"] = json!(false);
    Ok(settings)
}
