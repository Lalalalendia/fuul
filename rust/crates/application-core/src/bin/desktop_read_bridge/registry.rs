//! Local create operations for the ordinary workspace and disposable tests.
use fuul_application_core::desktop::AccountProjectLoader;
use fuul_storage_core::project_store::fixture_write::FixtureWriteSession;
use serde_json::{json, Value};

fn field<'a>(input: &'a Value, name: &str) -> Result<&'a str, String> {
    input[name]
        .as_str()
        .ok_or_else(|| format!("missing {name}"))
}

fn project(
    writer: &mut FixtureWriteSession,
    loader: &AccountProjectLoader,
    input: &Value,
) -> Result<(i64, i64), String> {
    let account = input["account"].as_i64().ok_or("invalid account")?;
    if loader.view().account() != Some(account) {
        return Err("selected account changed".into());
    }
    let id = writer
        .create_local_project(
            account,
            field(input, "url")?,
            field(input, "title")?,
            input["count"].as_i64().ok_or("invalid chapter count")?,
        )
        .map_err(|_| "cannot register book")?;
    Ok((account, id))
}

pub(crate) fn create(
    writer: Option<&mut FixtureWriteSession>,
    loader: &AccountProjectLoader,
    input: &Value,
) -> Result<Value, String> {
    let writer = writer.ok_or("local write mode not enabled")?;
    if loader.busy() || !writer.writes_available() {
        return Err("profile unavailable for registration".into());
    }
    if input["op"] == "catalog_account" {
        return writer
            .change_catalog_account(input)
            .map_err(|error| error.to_string());
    }
    if input["op"] == "catalog_toc" {
        return writer
            .attach_catalog_toc(input)
            .map_err(|_| "external catalog TOC attachment rejected".to_owned());
    }
    if input["op"] == "catalog_bind" {
        return writer
            .bind_catalog_original(input)
            .map_err(|_| "catalog binding rejected; review book and account".to_owned());
    }
    if input["op"] == "catalog_stage" {
        return writer
            .set_catalog_selection(input)
            .map_err(|_| "catalog selection unavailable or changed".to_owned());
    }
    if input["op"] == "workspace_keys" {
        return writer
            .manage_workspace_keys(input)
            .map_err(|_| "local Gemini settings unavailable".to_owned());
    }
    let (account, id) = match input["op"].as_str() {
        Some("create_account") => {
            let account = writer
                .create_local_account(
                    field(input, "url")?,
                    field(input, "login")?,
                    field(input, "agent")?,
                )
                .map_err(|_| "cannot register account")?;
            (account, account)
        }
        Some("create_project") => project(writer, loader, input)?,
        _ => return Err("unsupported registration".into()),
    };
    Ok(json!({"saved":true,"account":account,"id":id}))
}

pub(crate) fn preview_file() -> fuul_storage_core::Result<()> {
    let args: Vec<_> = std::env::args_os().skip(2).collect();
    let [path, pattern] = args.as_slice() else {
        return Err("expected source path and chapter pattern".into());
    };
    let pattern = pattern.to_str().ok_or("invalid chapter pattern")?;
    let preview = fuul_storage_core::project_store::fixture_write::local_file::preview(
        std::path::Path::new(path),
        pattern,
    )?;
    println!("{}", serde_json::to_string(&preview)?);
    Ok(())
}

pub(super) fn import_file(
    writer: &mut FixtureWriteSession,
    scope: (i64, i64),
    input: &Value,
) -> Result<bool, String> {
    Ok(writer
        .import_local_file(
            scope,
            std::path::Path::new(field(input, "path")?),
            field(input, "pattern")?,
            field(input, "fingerprint")?,
        )
        .is_ok())
}
