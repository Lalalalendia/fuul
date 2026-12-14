//! Isolated recorded publication acceptance, never a remote site adapter.
#[path = "fuul_publication_lab/boosty_recorded.rs"]
mod boosty_recorded;
#[path = "fuul_publication_lab/manual_export.rs"]
mod manual_export;
#[path = "fuul_publication_lab/recorded.rs"]
mod recorded;
#[path = "fuul_publication_lab/rulate_recorded.rs"]
mod rulate_recorded;

use chrono::NaiveDateTime;
use fuul_application_core::desktop_job_wire::emit;
use fuul_storage_core::{
    project_store::publication_review::{boosty_catalog, preview, ReviewRequest},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    io::{self, BufRead, Read},
    path::{Path, PathBuf},
};

struct Args {
    mode: String,
    root: PathBuf,
    owner: i64,
    project: i64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    selection: ReviewRequest,
    now: String,
    expected: Option<String>,
    consent: Option<String>,
    destination: Option<PathBuf>,
}

fn arguments() -> Result<Args> {
    let raw: Vec<_> = std::env::args_os().skip(1).collect();
    if raw.len() != 4 {
        return Err("expected MODE ROOT OWNER PROJECT".into());
    }
    let root = Path::new(&raw[1]);
    if !root.is_absolute() {
        return Err("absolute disposable profile required".into());
    }
    let root = root.canonicalize()?;
    let owner = raw[2].to_str().ok_or("invalid owner")?.parse::<i64>()?;
    let project = raw[3].to_str().ok_or("invalid project")?.parse::<i64>()?;
    if owner <= 0 || project <= 0 {
        return Err("invalid publication scope".into());
    }
    Ok(Args {
        mode: raw[0].to_str().ok_or("invalid mode")?.to_owned(),
        root,
        owner,
        project,
    })
}

fn read_request() -> Result<Request> {
    let mut bytes = Vec::new();
    io::stdin()
        .lock()
        .take(65537)
        .read_until(b'\n', &mut bytes)?;
    if bytes.len() > 65536 || bytes.pop() != Some(b'\n') {
        return Err("missing or oversized publication request".into());
    }
    Ok(serde_json::from_slice(&bytes)?)
}

fn scope(args: &Args, request: &Request) -> Result<()> {
    match &request.selection {
        ReviewRequest::Rulate(row) if row.account == args.owner && row.project == args.project => {
            Ok(())
        }
        ReviewRequest::Boosty(row) if row.project == args.project => {
            let catalog = boosty_catalog(
                &args.root.join("projects.sqlite3"),
                args.owner,
                args.project,
            )?;
            if row.posts.iter().all(|id| {
                catalog
                    .iter()
                    .any(|entry| entry["id"] == *id && entry["account_id"] == row.account)
            }) {
                Ok(())
            } else {
                Err("Boosty selection outside owner or ready queue".into())
            }
        }
        _ => Err("publication scope differs".into()),
    }
}

fn now(request: &Request) -> Result<NaiveDateTime> {
    Ok(NaiveDateTime::parse_from_str(
        &request.now,
        "%Y-%m-%dT%H:%M:%S",
    )?)
}

fn main() -> Result<()> {
    let args = arguments()?;
    let value = match args.mode.as_str() {
        "--catalog" => {
            json!({"posts":boosty_catalog(&args.root.join("projects.sqlite3"),args.owner,args.project)?})
        }
        "--review" => {
            let request = read_request()?;
            now(&request)?;
            scope(&args, &request)?;
            serde_json::to_value(preview(
                &args.root.join("projects.sqlite3"),
                &request.selection,
                &request.now,
            )?)?
        }
        "--workspace-export" => manual_export::run(&args, read_request()?)?,
        "--events" => recorded::run(&args, read_request()?)?,
        _ => return Err("unsupported recorded publication mode".into()),
    };
    emit(&value)
}
