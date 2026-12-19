//! Explicit fixture-only write integration; no production profile opening.
use fuul_application_core::desktop::AccountProjectLoader;
use fuul_storage_core::project_store::fixture_write::FixtureWriteSession;
use serde_json::{json, Value};
#[path = "ai_studio.rs"]
mod ai_studio;
pub(crate) use ai_studio::run as ai_studio_run;
#[path = "write_candidate/authority.rs"]
mod authority;
pub use authority::{Authority, Mode};
#[path = "registry.rs"]
mod registry;
pub(crate) use registry::{create as create_registry, preview_file};
#[path = "write_candidate/exchange.rs"]
mod exchange;
pub(crate) use exchange::run as chapter_exchange;

pub fn pin(
    writer: Option<&mut FixtureWriteSession>,
    loader: &mut AccountProjectLoader,
    input: &Value,
) -> Result<(), String> {
    let writer = writer.ok_or("fixture write mode not enabled")?;
    if !writer.writes_available() {
        return Err("manual glossary recovery required".into());
    }
    let account = input["account"].as_i64().ok_or("invalid account")?;
    let id = input["id"].as_i64().ok_or("invalid project")?;
    let pinned = input["pinned"].as_bool().ok_or("invalid pin flag")?;
    if loader.busy()
        || loader.view().account() != Some(account)
        || !loader
            .view()
            .rows()
            .any(|row| row["id"].as_i64() == Some(id))
    {
        return Err("project is not in the current visible account".into());
    }
    writer
        .set_pinned(account, id, pinned)
        .map_err(|_| "cannot save pinned state")?;
    // Request authoritative rows again, retaining selection/filter/sort state.
    loader.request(Some(account))
}

pub fn edit_chapter(
    writer: Option<&mut FixtureWriteSession>,
    loader: &AccountProjectLoader,
    input: &Value,
) -> Result<Value, String> {
    let writer = writer.ok_or("fixture write mode not enabled")?;
    if !writer.writes_available() {
        return Err("manual glossary recovery required".into());
    }
    let account = input["account"].as_i64().ok_or("invalid account")?;
    let id = input["id"].as_i64().ok_or("invalid project")?;
    let source = input["source"].as_i64().ok_or("invalid source")?;
    let chapter = input["chapter"].as_i64().ok_or("invalid chapter")?;
    let expected = input["revision"].as_str().ok_or("missing revision")?;
    let text = input["text"].as_str().ok_or("missing edited text")?;
    if loader.busy()
        || loader.view().account() != Some(account)
        || !loader
            .view()
            .rows()
            .any(|row| row["id"].as_i64() == Some(id))
    {
        return Err("project is not in the current visible account".into());
    }
    // Ordinary conflicts are a command-level rejection, not a broken main
    // window connection. No successful result is synthesized on errors.
    let saved = match input["op"].as_str() {
        Some("source_edit") => writer.edit_source(account, id, source, chapter, expected, text),
        Some("translation_edit") => {
            writer.edit_translation(account, id, source, chapter, expected, text)
        }
        _ => return Err("unsupported edit".into()),
    }
    .is_ok();
    Ok(json!({"saved":saved,"project_id":id,"source":source,"chapter":chapter}))
}

fn chapter_ids(input: &Value, key: &str) -> Result<Vec<i64>, String> {
    let values = input[key].as_array().ok_or("missing chapter selection")?;
    if values.is_empty() || values.len() > 512 {
        return Err("invalid chapter selection size".into());
    }
    values
        .iter()
        .map(|value| {
            value
                .as_i64()
                .filter(|id| *id > 0)
                .ok_or("invalid chapter ID".into())
        })
        .collect()
}

fn link_control(
    writer: &mut FixtureWriteSession,
    input: &Value,
    account: i64,
    project: i64,
    source: i64,
    add: bool,
) -> Result<bool, String> {
    let remote = chapter_ids(input, "rulate_ids")?;
    let local = if add {
        Some(chapter_ids(input, "source_indexes")?)
    } else {
        None
    };
    Ok(writer
        .edit_chapter_links(account, project, source, local.as_deref(), &remote)
        .is_ok())
}

pub fn project_control(
    writer: Option<&mut FixtureWriteSession>,
    loader: &AccountProjectLoader,
    input: &Value,
) -> Result<Value, String> {
    let writer = writer.ok_or("fixture write mode not enabled")?;
    if !writer.writes_available() {
        return Err("manual glossary recovery required".into());
    }
    let account = input["account"].as_i64().ok_or("invalid account")?;
    let id = input["id"].as_i64().ok_or("invalid project")?;
    let source = input["source"].as_i64().ok_or("invalid source")?;
    // A modal project can remain open after its lifecycle hides it under
    // the current filter. SQL still checks the exact project/account scope.
    if loader.busy() || loader.view().account() != Some(account) {
        return Err("project account is no longer current".into());
    }
    let saved =
        if input["op"] == "project_delete" && input["consent"] == "DELETE_LOCAL_PROJECT_BATCH" {
            if source != 0 {
                return Err("invalid batch deletion scope".into());
            }
            delete_batch_control(writer, loader, input, account, id)?
        } else {
            project_action(writer, input, account, id, source)?
        };
    Ok(json!({"saved":saved,"project_id":id,"source":source}))
}

fn project_action(
    writer: &mut FixtureWriteSession,
    input: &Value,
    account: i64,
    id: i64,
    source: i64,
) -> Result<bool, String> {
    match input["op"].as_str() {
        Some("source_monitor_flag") => monitor_flag_control(writer, input, account, id, source),
        Some("chapter_link") => link_control(writer, input, account, id, source, true),
        Some("chapter_unlink") => link_control(writer, input, account, id, source, false),
        _ if source == 0 => project_only_action(writer, input, account, id),
        _ => Err("unsupported project control".into()),
    }
}

fn project_only_action(
    writer: &mut FixtureWriteSession,
    input: &Value,
    account: i64,
    id: i64,
) -> Result<bool, String> {
    match input["op"].as_str() {
        Some("file_import") => registry::import_file(writer, (account, id), input),
        Some("project_delete") => delete_control(writer, input, account, id),
        Some("source_add") => add_source_control(writer, input, account, id),
        Some("project_lifecycle") => lifecycle_control(writer, input, account, id),
        Some("glossary_edit") => glossary_control(writer, input, account, id),
        _ => Err("unsupported project control".into()),
    }
}

fn delete_batch_control(
    writer: &mut FixtureWriteSession,
    loader: &AccountProjectLoader,
    input: &Value,
    account: i64,
    id: i64,
) -> Result<bool, String> {
    let ids = chapter_ids(input, "ids")?;
    let visible = loader
        .view()
        .rows()
        .filter_map(|row| row["id"].as_i64())
        .collect::<std::collections::BTreeSet<_>>();
    if ids.first() != Some(&id) || ids.iter().any(|id| !visible.contains(id)) {
        return Err("batch deletion is outside visible account".into());
    }
    let timestamp =
        chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now()).to_rfc3339();
    Ok(writer
        .delete_local_projects(account, &ids, &timestamp)
        .is_ok())
}

fn delete_control(
    writer: &mut FixtureWriteSession,
    input: &Value,
    account: i64,
    id: i64,
) -> Result<bool, String> {
    if input["consent"] != "DELETE_LOCAL_PROJECT" {
        return Err("explicit local deletion consent required".into());
    }
    let timestamp =
        chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now()).to_rfc3339();
    Ok(writer
        .delete_local_project(
            account,
            id,
            input["url"].as_str().ok_or("missing project URL")?,
            &timestamp,
        )
        .is_ok())
}

fn add_source_control(
    writer: &mut FixtureWriteSession,
    input: &Value,
    account: i64,
    id: i64,
) -> Result<bool, String> {
    Ok(writer
        .add_public_source(
            account,
            id,
            input["url"].as_str().ok_or("missing source URL")?,
        )
        .is_ok())
}

fn lifecycle_control(
    writer: &mut FixtureWriteSession,
    input: &Value,
    account: i64,
    id: i64,
) -> Result<bool, String> {
    Ok(writer
        .set_project_lifecycle(
            account,
            id,
            input["expected"]
                .as_str()
                .ok_or("missing lifecycle snapshot")?,
            input["state"].as_str().ok_or("missing lifecycle state")?,
        )
        .is_ok())
}

fn glossary_control(
    writer: &mut FixtureWriteSession,
    input: &Value,
    account: i64,
    id: i64,
) -> Result<bool, String> {
    Ok(writer
        .edit_glossary(
            account,
            id,
            input["revision"]
                .as_str()
                .ok_or("missing glossary revision")?,
            input["changes"]
                .as_array()
                .ok_or("missing glossary patch")?,
        )
        .is_ok())
}

fn monitor_flag_control(
    writer: &mut FixtureWriteSession,
    input: &Value,
    account: i64,
    project: i64,
    source: i64,
) -> Result<bool, String> {
    let expected = input["expected"]
        .as_bool()
        .ok_or("missing monitor snapshot")?;
    let enabled = input["enabled"].as_bool().ok_or("missing monitor flag")?;
    Ok(writer
        .set_source_monitor_flag(
            fuul_storage_core::project_store::workspace_exchange::Scope {
                account,
                project,
                source,
            },
            expected,
            enabled,
        )
        .is_ok())
}
