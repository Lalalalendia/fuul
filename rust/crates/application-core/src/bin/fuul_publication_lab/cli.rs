//! Shared command scope and bounded request framing.
use chrono::NaiveDateTime;
use fuul_storage_core::{
    project_store::publication_review::{boosty_catalog, ReviewRequest},
    Result,
};
use serde::Deserialize;
use std::{
    io::{self, BufRead, Read},
    path::{Path, PathBuf},
};

pub(super) struct Args {
    pub(super) mode: String,
    pub(super) root: PathBuf,
    pub(super) owner: i64,
    pub(super) project: i64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    pub(super) selection: ReviewRequest,
    pub(super) now: String,
    pub(super) expected: Option<String>,
    pub(super) consent: Option<String>,
    pub(super) destination: Option<PathBuf>,
}

pub(super) fn arguments() -> Result<Args> {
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

pub(super) fn read_request<T: serde::de::DeserializeOwned>() -> Result<T> {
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

pub(super) fn scope(args: &Args, request: &Request) -> Result<()> {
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

pub(super) fn now(request: &Request) -> Result<NaiveDateTime> {
    Ok(NaiveDateTime::parse_from_str(
        &request.now,
        "%Y-%m-%dT%H:%M:%S",
    )?)
}
