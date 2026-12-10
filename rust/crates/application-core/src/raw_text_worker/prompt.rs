//! Explicit prompt settings; custom tasks bypass standard system/context injection.
use crate::types::{Error, Result};
use fuul_source_core::{chapter_context::sha, glossary_discovery::OrderedObject, raw_text};
use serde_json::{json, Value};

pub struct RawPromptSettings {
    pub default_prompt: String,
    pub glossary: OrderedObject,
    pub authority: Value,
    pub advisory_limit: i64,
    pub use_system_instruction: bool,
}

impl RawPromptSettings {
    pub(crate) fn scope(&self, model: &str, request: &Value) -> String {
        sha(&json!([
            model,
            request,
            self.default_prompt,
            self.glossary,
            self.authority,
            self.advisory_limit,
            self.use_system_instruction
        ])
        .to_string())
    }

    pub(super) fn prepare(&self, payload: &Value, request: &Value) -> Result<Value> {
        if payload[0] != "raw_text_translation"
            || payload.as_array().is_none_or(|v| v.len() != 3)
            || !request.is_object()
        {
            return Err(Error::InvalidConfiguration);
        }
        let source = payload[1]
            .as_str()
            .filter(|s| !s.trim().is_empty())
            .ok_or(Error::InvalidConfiguration)?;
        let custom = payload[2].as_str().ok_or(Error::InvalidConfiguration)?;
        let glossary = if custom.is_empty() {
            if self.default_prompt.trim().is_empty() {
                return Err(Error::InvalidConfiguration);
            }
            raw_text::glossary(source, &self.glossary, &self.authority, self.advisory_limit)
                .map_err(|_| Error::InvalidConfiguration)?
        } else {
            String::new()
        };
        let prompt = raw_text::prompt(source, custom, &self.default_prompt, &glossary)
            .map_err(|_| Error::InvalidConfiguration)?;
        let mut settings = request.clone();
        settings["prompt"] = json!(prompt);
        settings["allow_incomplete"] = json!(true);
        if !custom.is_empty() || !self.use_system_instruction {
            settings["system_instruction"] = Value::Null;
        }
        Ok(settings)
    }
}
