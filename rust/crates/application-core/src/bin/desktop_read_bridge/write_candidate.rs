//! Explicit fixture-only write integration; no production profile opening.
use fuul_application_core::desktop::AccountProjectLoader;
use fuul_storage_core::project_store::fixture_write::FixtureWriteSession;
use serde_json::{json, Value};
use std::{path::Path, time::SystemTime};

pub fn open(db: &Path) -> Result<FixtureWriteSession, Box<dyn std::error::Error>> {
    if db.file_name().and_then(|n| n.to_str()) != Some("projects.sqlite3") {
        return Err("fixture writer requires projects.sqlite3".into());
    }
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    FixtureWriteSession::open(db.parent().ok_or("missing profile root")?, &timestamp)
}

pub fn pin(
    writer: Option<&mut FixtureWriteSession>,
    loader: &mut AccountProjectLoader,
    input: &Value,
) -> Result<(), String> {
    let writer = writer.ok_or("fixture write mode not enabled")?;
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
