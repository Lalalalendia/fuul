//! Build original phase-specific prompts from the owned queue payload.
use super::contract::{GlossaryRequest, Phase, Prepared};
use crate::types::{Error, Result};
use fuul_source_core::{glossary_discovery, glossary_reference, translation_prompt};
use fuul_storage_core::queue::{glossary::DiscoverySource, Finalization, Queue};
use serde_json::{json, Value};

const DEFAULT_PROMPT: &str = include_str!(
    "../../../../../src/full_cycle_app/resources/translation/default_glossary_prompt.txt"
);

fn rows(value: &Value) -> Vec<Value> {
    value.as_array().cloned().unwrap_or_default()
}

fn envelope(input: &GlossaryRequest<'_>, prompt: Value) -> Result<Value> {
    let mut settings = input.request.settings.clone();
    if !settings.is_object() || !prompt[0].is_string() {
        return Err(Error::InvalidConfiguration);
    }
    settings["prompt"] = prompt[0].clone();
    settings["system_instruction"] = prompt[1].clone();
    settings["allow_incomplete"] = json!(false);
    Ok(settings)
}

fn discovery(
    owned: &Finalization,
    input: &GlossaryRequest<'_>,
    db: &[Value],
    mode: &str,
) -> Result<Prepared> {
    let source = DiscoverySource::load(owned.payload()).map_err(|_| Error::Storage)?;
    let config = input.prompt_settings;
    let initial = config
        .get("reference_glossary_list")
        .unwrap_or(&config["initial_glossary_list"]);
    let settings = if source
        .documents()
        .iter()
        .all(|doc| doc["text"].as_str().is_some_and(|s| s.trim().is_empty()))
    {
        None
    } else {
        let documents =
            serde_json::to_string(source.documents()).map_err(|_| Error::InvalidConfiguration)?;
        let prompt = translation_prompt::discovery_prompt(
            &documents,
            config,
            db,
            input.use_system_instruction,
        )
        .map_err(|_| Error::InvalidConfiguration)?;
        Some(envelope(input, prompt)?)
    };
    Ok(Prepared {
        phase: Phase::Discovery {
            source,
            initial: rows(initial),
            non_terms: rows(&config["effective_non_terms"]),
            mode: mode.to_owned(),
            batch_size: input.canonization_batch_size,
        },
        settings,
    })
}

fn canonization(
    owned: &Finalization,
    input: &GlossaryRequest<'_>,
    db: &[Value],
) -> Result<Prepared> {
    let candidates = owned.payload()[3]["candidates"]
        .as_array()
        .ok_or(Error::InvalidConfiguration)?;
    let phase = Phase::Canonization {
        force: input.force_accept,
    };
    if candidates.is_empty() {
        return Ok(Prepared {
            phase,
            settings: None,
        });
    }
    let target = glossary_discovery::canonization_target(candidates)
        .map_err(|_| Error::InvalidConfiguration)?;
    let mut config = input.prompt_settings.clone();
    config["glossary_runtime_mode"] = json!("canonization");
    let (formatted, filtered_count) = match input.canonization_context {
        Some(context) => (context.formatted.to_owned(), context.filtered_count),
        None => {
            let initial = config
                .get("reference_glossary_list")
                .unwrap_or(&config["initial_glossary_list"]);
            let mode = config["glossary_merge_mode"]
                .as_str()
                .unwrap_or("supplement");
            let merged = if rows(initial).is_empty() {
                db.to_vec()
            } else {
                glossary_discovery::merge(&rows(initial), db, mode)
            };
            glossary_reference::format_reference(&merged, &target, &config)
        }
    };
    let prompt = translation_prompt::generation_prompt(
        &target,
        &config,
        db,
        DEFAULT_PROMPT,
        &formatted,
        filtered_count,
        input.use_system_instruction,
    )
    .map_err(|_| Error::InvalidConfiguration)?;
    Ok(Prepared {
        phase,
        settings: Some(envelope(input, prompt)?),
    })
}

pub(super) fn build(
    queue: &Queue,
    owned: &Finalization,
    input: &GlossaryRequest<'_>,
) -> Result<Prepared> {
    let config = input.prompt_settings;
    let mode = config
        .get("glossary_merge_mode")
        .and_then(Value::as_str)
        .unwrap_or("supplement");
    if !config.is_object()
        || !input.request.settings.is_object()
        || !matches!(mode, "supplement" | "update" | "accumulate")
        || owned.payload()[0] != "glossary_batch_task"
        || !owned.debts().is_empty()
    {
        return Err(Error::InvalidConfiguration);
    }
    let db = queue
        .glossary_rows(mode, false)
        .map_err(|_| Error::Storage)?;
    match owned.payload()[3]["phase"].as_str() {
        Some("discovery") => discovery(owned, input, &db, mode),
        Some("canonization") => canonization(owned, input, &db),
        _ => Err(Error::InvalidConfiguration),
    }
}
