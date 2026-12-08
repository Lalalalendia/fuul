//! Runtime model cards: the immutable Python resource remains authoritative.
use crate::{text, Result};
use serde_json::{json, Value};
use std::collections::HashSet;

const PACKAGED: &str =
    include_str!("../../../../src/full_cycle_app/resources/translation/api_providers.json");
pub const DEFAULT_MODEL: &str = "Gemini 3.8 Flash";
pub const MODELS_URL: &str = "https://generativelanguage.googleapis.com/v1beta/models";

pub struct Catalog {
    providers: Value,
    models: Value,
}

impl Catalog {
    pub fn packaged() -> Result<Self> {
        let mut providers: Value = serde_json::from_str(PACKAGED)?;
        providers["dry_run"] = json!({
            "display_name":"Пробный запуск","visible":false,
            "handler_class":"DryRunApiHandler","file_suffix":"_dry_run.html",
            "reset_policy":{"type":"rolling","duration_hours":999},
            "models":{"dry-run-model":{"id":"dry-run-model","rpm":1000}}
        });
        let mut models = json!({});
        for (provider, data) in providers.as_object().ok_or("provider map")? {
            if let Some(cards) = data["models"].as_object() {
                for (name, card) in cards {
                    let mut card = card.clone();
                    card["provider"] = json!(provider);
                    models[name] = card;
                }
            }
        }
        Ok(Self { providers, models })
    }

    pub fn providers(&self) -> &Value {
        &self.providers
    }

    pub fn models(&self) -> &Value {
        &self.models
    }

    pub fn gemini_card(&self, id: &str) -> Option<&Value> {
        self.providers["gemini"]["models"]
            .as_object()?
            .values()
            .find(|card| text(&card["id"]).trim() == id.trim() && !id.trim().is_empty())
    }

    pub fn register(&mut self, records: &[Value]) -> Vec<String> {
        let mut known = self.providers["gemini"]["models"]
            .as_object()
            .into_iter()
            .flat_map(|m| m.values())
            .map(|v| text(&v["id"]).to_owned())
            .collect::<HashSet<_>>();
        let mut added = Vec::new();
        for record in records.iter().filter(|v| v.is_object()) {
            let id = normalized_id(record, &["id", "baseModelId", "name"]);
            if id.is_empty() || !known.insert(id.clone()) {
                continue;
            }
            let name = self.unique_name(record, &id);
            let mut card = json!({
                "id":id,"rpm":2,"tpm":250000,"rpd":0,
                "context_length":positive(&record["inputTokenLimit"],230000),
                "needs_chunking":true,"max_concurrent_requests":2,
                "max_output_tokens":positive(&record["outputTokenLimit"],32768),
                "min_thinking_budget":false,"discovered":true,
                "omit_sampling_parameters":id.starts_with("gemini-3")
            });
            self.providers["gemini"]["models"][&name] = card.clone();
            card["provider"] = json!("gemini");
            self.models[&name] = card;
            added.push(name);
        }
        added
    }

    fn unique_name(&self, record: &Value, id: &str) -> String {
        let mut name = first_text(record, &["displayName", "display_name"])
            .trim()
            .to_owned();
        if name.is_empty() {
            name = id.to_owned();
        }
        if self.models.get(&name).is_some() {
            name += " [API]";
        }
        let base = name.clone();
        let mut suffix = 2;
        while self.models.get(&name).is_some() {
            name = format!("{base} {suffix}");
            suffix += 1;
        }
        name
    }
}

fn first_text<'a>(v: &'a Value, keys: &[&str]) -> &'a str {
    keys.iter()
        .map(|key| text(&v[*key]))
        .find(|s| !s.is_empty())
        .unwrap_or("")
}

fn normalized_id(v: &Value, keys: &[&str]) -> String {
    let id = first_text(v, keys).trim();
    id.strip_prefix("models/").unwrap_or(id).to_owned()
}

fn positive(v: &Value, fallback: i64) -> i64 {
    v.as_i64()
        .or_else(|| v.as_f64().map(|n| n as i64))
        .or_else(|| v.as_str().and_then(|s| s.trim().parse().ok()))
        .filter(|n| *n > 0)
        .unwrap_or(fallback)
}

pub fn discovery_page(payload: &Value, seen: &mut HashSet<String>) -> (Vec<Value>, String) {
    let mut result = Vec::new();
    if let Some(models) = payload["models"].as_array() {
        for raw in models.iter().filter(|v| v.is_object()) {
            let methods = if raw["supportedGenerationMethods"].is_null() {
                &raw["supportedActions"]
            } else {
                &raw["supportedGenerationMethods"]
            };
            let generate = methods.as_array().is_some_and(|a| {
                a.iter()
                    .any(|m| text(m).trim().eq_ignore_ascii_case("generatecontent"))
            });
            let id = normalized_id(raw, &["baseModelId", "name"]);
            if generate && !id.is_empty() && seen.insert(id.clone()) {
                let mut model = raw.clone();
                model["id"] = json!(id);
                result.push(model);
            }
        }
    }
    (result, text(&payload["nextPageToken"]).trim().to_owned())
}
