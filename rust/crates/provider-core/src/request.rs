//! Exact historical REST envelope. Credentials live in ephemeral headers only.
use crate::{text, truth, Result};
use serde_json::{json, Value};

pub struct Request {
    pub url: String,
    pub headers: Value,
    pub payload: Value,
    pub timeout_seconds: f64,
}

pub fn build(model: &Value, provider: &Value, settings: &Value, api_key: &str) -> Result<Request> {
    let id = text(&model["id"]).trim();
    // Discovery is an untrusted source of path components; refuse URL injection.
    if id.is_empty()
        || !id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
    {
        return Err("invalid model id".into());
    }
    let stream = settings["stream"].as_bool().unwrap_or(true);
    let operation = if stream {
        "streamGenerateContent"
    } else {
        "generateContent"
    };
    let mut generation = json!({});
    if !truth(&model["omit_sampling_parameters"]) && !id.starts_with("gemini-3") {
        generation["temperature"] = if settings["temperature_override"].is_null() {
            settings["temperature"].clone()
        } else {
            settings["temperature_override"].clone()
        };
    }
    if !settings["max_output_tokens"].is_null() {
        generation["maxOutputTokens"] = settings["max_output_tokens"].clone();
    } else if truth(&settings["allow_incomplete"]) && !stream {
        let limit = model["max_output_tokens"].as_f64().unwrap_or(8192.0);
        generation["maxOutputTokens"] = json!((limit * 0.98) as i64);
    }
    if let Some(thinking) = thinking_config(model, settings) {
        generation["thinkingConfig"] = thinking;
    }
    let safety = [
        "HARM_CATEGORY_HATE_SPEECH",
        "HARM_CATEGORY_SEXUALLY_EXPLICIT",
        "HARM_CATEGORY_DANGEROUS_CONTENT",
        "HARM_CATEGORY_HARASSMENT",
    ]
    .map(|category| json!({"category":category,"threshold":"BLOCK_NONE"}));
    let mut payload = json!({
        "contents":[{"parts":[{"text":text(&settings["prompt"])}]}],
        "generationConfig":generation,"safetySettings":safety
    });
    let instruction = text(&settings["system_instruction"]);
    if !instruction.is_empty() {
        payload["systemInstruction"] = json!({"parts":[{"text":instruction}]});
    }
    Ok(Request {
        url: format!("https://generativelanguage.googleapis.com/v1beta/models/{id}:{operation}"),
        headers: json!({"Content-Type":"application/json","x-goog-api-key":api_key.trim()}),
        payload,
        timeout_seconds: provider["base_timeout"].as_f64().unwrap_or(600.0),
    })
}

fn thinking_config(model: &Value, settings: &Value) -> Option<Value> {
    let minimum = &model["min_thinking_budget"];
    if minimum == &Value::Bool(false) {
        return None;
    }
    let enabled = truth(&settings["thinking_enabled"]);
    if let Some(level) = minimum.as_str() {
        let selected = if enabled && truth(&settings["thinking_level"]) {
            text(&settings["thinking_level"])
        } else {
            level
        };
        return (!selected.is_empty())
            .then(|| json!({"thinkingLevel":selected.trim().to_lowercase()}));
    }
    let min = minimum.as_i64().unwrap_or(0);
    let user = settings["thinking_budget"].as_i64().unwrap_or(0);
    let budget = if enabled && user == -1 {
        -1
    } else if enabled {
        if min > 0 {
            user.max(min)
        } else {
            user
        }
    } else {
        min.max(0)
    };
    Some(json!({"thinkingBudget":budget}))
}
