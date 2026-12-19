//! Local Qt adapter; default query-only, with an explicit disposable write candidate.
#[path = "desktop_read_bridge/card_once.rs"]
mod card_once;
#[path = "desktop_read_bridge/display.rs"]
mod display;
#[path = "desktop_read_bridge/publication_once.rs"]
mod publication_once;
#[path = "desktop_read_bridge/workspace.rs"]
mod workspace;
#[path = "desktop_read_bridge/write_candidate.rs"]
mod write_candidate;

use chrono::NaiveDate;
use fuul_application_core::desktop::{AccountProjectLoader, LifecycleFilters};
use fuul_storage_core::project_store::{desktop_read, fixture_write::FixtureWriteSession};
use serde_json::{json, Value};
use std::{
    io::{self, BufRead, Write},
    path::{Path, PathBuf},
};

type Answer = Result<Value, String>;

fn local_date(input: &Value) -> Result<NaiveDate, String> {
    NaiveDate::parse_from_str(
        input["today"].as_str().ok_or("missing local date")?,
        "%Y-%m-%d",
    )
    .map_err(|_| "invalid local date".into())
}

fn view(loader: &AccountProjectLoader, input: &Value) -> Answer {
    let today = local_date(input)?;
    let rows = loader
        .view()
        .rows()
        .map(|row| display::project(row, today))
        .collect::<Vec<_>>();
    Ok(json!({
        "account": loader.view().account(),
        "rows": rows,
        "selected": loader.view().selected_ids(),
        "error": loader.error().is_some()
    }))
}

fn filters(input: &Value) -> Result<LifecycleFilters, String> {
    let flag = |name| input[name].as_bool().ok_or("invalid lifecycle filter");
    Ok(LifecycleFilters {
        active: flag("active")?,
        completed: flag("completed")?,
        archive: flag("archive")?,
    })
}

fn account(input: &Value) -> Result<Option<i64>, String> {
    if input["account"].is_null() {
        return Ok(None);
    }
    input["account"]
        .as_i64()
        .filter(|&id| id >= 0)
        .map(Some)
        .ok_or_else(|| "invalid account identity".into())
}

fn selected(input: &Value) -> Result<Vec<i64>, String> {
    input["ids"]
        .as_array()
        .ok_or("invalid selection")?
        .iter()
        .map(|v| {
            v.as_i64()
                .filter(|&id| id > 0)
                .ok_or("invalid project ID".into())
        })
        .collect()
}

fn sort_view(loader: &mut AccountProjectLoader, input: &Value) -> Answer {
    let column = input["column"]
        .as_i64()
        .and_then(|v| i32::try_from(v).ok())
        .ok_or("invalid sort column")?;
    let descending = input["descending"].as_bool().ok_or("invalid sort order")?;
    loader
        .view_mut()
        .set_sort(column, descending, local_date(input)?)?;
    view(loader, input)
}

fn execute(
    db: &Path,
    loader: &mut AccountProjectLoader,
    writer: Option<&mut FixtureWriteSession>,
    writable: bool,
    input: &Value,
) -> Answer {
    match input["op"].as_str().unwrap_or("") {
        "accounts" => Ok(json!({
            "accounts": desktop_read::accounts(db).map_err(|_| "cannot read account list")?,
            "legacy": desktop_read::unassigned_project_count(db).map_err(|_| "cannot count legacy projects")?,
            "fixture_writable": writable
        })),
        "choose" => {
            loader.request(account(input)?)?;
            view(loader, input)
        }
        "filters" => {
            loader.view_mut().set_filters(filters(input)?);
            view(loader, input)
        }
        "sort" => sort_view(loader, input),
        "select_ids" => {
            loader.view_mut().select(&selected(input)?);
            Ok(Value::Null)
        }
        "pin" => {
            write_candidate::pin(writer, loader, input)?;
            view(loader, input)
        }
        "source_edit" | "translation_edit" => write_candidate::edit_chapter(writer, loader, input),
        "project_lifecycle"
        | "chapter_link"
        | "chapter_unlink"
        | "glossary_edit"
        | "file_import"
        | "source_add"
        | "project_delete"
        | "source_monitor_flag" => write_candidate::project_control(writer, loader, input),
        "create_account" | "create_project" | "workspace_keys" | "catalog_stage"
        | "catalog_bind" | "catalog_toc" | "catalog_account" => {
            write_candidate::create_registry(writer, loader, input)
        }
        "poll" if loader.poll() => view(loader, input),
        "poll" => Ok(Value::Null),
        _ => Err("unsupported desktop command".into()),
    }
}

fn database() -> Result<(PathBuf, write_candidate::Mode), String> {
    let mut args = std::env::args_os().skip(1);
    let path = PathBuf::from(args.next().ok_or("expected absolute database path")?);
    let mode = match args.next() {
        None => write_candidate::Mode::ReadOnly,
        Some(arg) if arg == "--fixture-write" => write_candidate::Mode::Persistent,
        Some(arg) if arg == "--managed-disposable-profile" => write_candidate::Mode::Managed,
        Some(arg) if arg == "--managed-live-profile" => write_candidate::Mode::Live,
        Some(_) => return Err("unsupported desktop mode".into()),
    };
    if args.next().is_some() || !path.is_absolute() || !path.is_file() {
        return Err("existing absolute database path required".into());
    }
    let path = path.canonicalize().map_err(|_| "database unavailable")?;
    Ok((path, mode))
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mode = std::env::args_os().nth(1);
    if mode.as_deref().and_then(std::ffi::OsStr::to_str) == Some("--ai-studio-web") {
        return write_candidate::ai_studio_run();
    }
    if let Some(
        option @ ("--import-workspace"
        | "--attach-live-workspace"
        | "--check-workspace"
        | "--prepare-rulate-driver"
        | "--rulate-auth"
        | "--linked-network-scan"
        | "--rulate-publish"
        | "--rulate-sync-toc"
        | "--rulate-import-books"
        | "--rulate-ad-settings"
        | "--rulate-ads-review"
        | "--rulate-ads"
        | "--rulate-bulk-ads-review"
        | "--rulate-bulk-ads"
        | "--rulate-reupload-review"
        | "--rulate-reupload"
        | "--workspace-auto"
        | "--workspace-auto-run"
        | "--workspace-boosty-accounts"
        | "--workspace-erolate"
        | "--workspace-erolate-sync"
        | "--workspace-erolate-ad-apply"
        | "--workspace-erolate-ad-batch"
        | "--workspace-erolate-ad-reconcile"
        | "--workspace-boosty-profile"
        | "--workspace-boosty-check"
        | "--workspace-boosty-publish"),
    ) = mode.as_deref().and_then(std::ffi::OsStr::to_str)
    {
        return workspace::run(option);
    }
    if let Some(
        option @ ("--workspace-source-review"
        | "--workspace-source-monitor"
        | "--workspace-source-monitor-tick"
        | "--workspace-source-collect"
        | "--workspace-auto-source-review"
        | "--workspace-auto-source-collect"),
    ) = mode.as_deref().and_then(std::ffi::OsStr::to_str)
    {
        return workspace::run(option);
    }
    if mode.as_deref().and_then(std::ffi::OsStr::to_str) == Some("--workspace-chapter-exchange") {
        return write_candidate::chapter_exchange();
    }
    if mode.as_deref().and_then(std::ffi::OsStr::to_str) == Some("--preview-source-file") {
        return write_candidate::preview_file();
    }
    if mode.as_deref().and_then(std::ffi::OsStr::to_str) == Some("--card-publication") {
        return publication_once::run();
    }
    if let Some(
        option @ ("--card-read"
        | "--card-metrics"
        | "--card-quick-review"
        | "--card-chapter"
        | "--account-report"
        | "--book-catalog"
        | "--linked-network"),
    ) = mode.as_deref().and_then(std::ffi::OsStr::to_str)
    {
        return card_once::run(option);
    }
    let (db, mode) = database()?;
    // The loader is joined before the write authority and owner lease drop.
    let mut authority = write_candidate::Authority::open(&db, mode)?;
    let mut loader = AccountProjectLoader::new(db.clone());
    let stdout = io::stdout();
    let mut out = stdout.lock();
    for line in io::stdin().lock().lines() {
        let line = line?;
        if line.len() > 262_144 {
            return Err("desktop command too large".into());
        }
        let input: Value = serde_json::from_str(&line)?;
        let result = authority.command(&db, &input, |writer, writable| {
            execute(&db, &mut loader, writer, writable, &input)
        });
        let mut reply = json!({
            "op": input["op"], "epoch": input["epoch"], "busy": loader.busy()
        });
        match result {
            Ok(value) => {
                reply["ok"] = json!(true);
                reply["value"] = value;
            }
            Err(_) => {
                reply["ok"] = json!(false);
            }
        }
        serde_json::to_writer(&mut out, &reply)?;
        out.write_all(b"\n")?;
        out.flush()?;
    }
    Ok(())
}
