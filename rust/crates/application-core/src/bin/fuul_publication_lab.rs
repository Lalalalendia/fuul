//! Isolated recorded publication acceptance, never a remote site adapter.
#[path = "fuul_publication_lab/boosty_recorded.rs"]
mod boosty_recorded;
#[path = "fuul_publication_lab/rulate_recorded.rs"]
mod rulate_recorded;

use chrono::NaiveDateTime;
use fuul_application_core::desktop_job_wire::{acknowledge, emit};
use fuul_storage_core::{
    project_store::{
        fixture_write::FixtureWriteSession,
        publication_review::{boosty_catalog, preview, ReviewRequest},
        ProjectStore,
    },
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    io::{self, BufRead, Read},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::SystemTime,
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

fn stop_signal() -> Arc<AtomicBool> {
    let stop = Arc::new(AtomicBool::new(false));
    let reader = stop.clone();
    std::thread::spawn(move || {
        let mut bytes = Vec::new();
        // One later line or EOF is cancellation. This thread never owns storage.
        let _ = io::stdin().lock().take(32).read_until(b'\n', &mut bytes);
        reader.store(true, Ordering::Release);
    });
    stop
}

fn run_recorded(args: &Args, request: Request) -> Result<Value> {
    let expected = request
        .expected
        .as_deref()
        .ok_or("missing approved fingerprint")?;
    if request.consent.as_deref() != Some("RUN_RECORDED_PUBLICATION_ONLY") {
        return Err("recorded publication consent required".into());
    }
    let local_now = now(&request)?;
    FixtureWriteSession::check_recorded_publication(&args.root)?;
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(&args.root, &timestamp)?;
    let store = writer.recorded_publication_store()?;
    if store.get_project(args.project)?["account_id"] != args.owner {
        return Err("publication owner changed".into());
    }
    scope(args, &request)?;
    let review = match &request.selection {
        ReviewRequest::Rulate(row) => store.review_rulate(row)?.1,
        ReviewRequest::Boosty(row) => store.review_boosty(row, &request.now)?,
    };
    review.require(expected)?;
    let total = review.summary["items"]
        .as_array()
        .ok_or("missing items")?
        .len();
    if !acknowledge("publish", 0, total)? {
        return Ok(terminal("CANCELLED", expected, total, json!([]), 0));
    }
    let stop = stop_signal();
    let (result, saved) = execute(store, request.selection, expected, local_now, stop)?;
    Ok(terminal("SETTLED", expected, total, result, saved))
}

fn execute(
    store: &mut ProjectStore,
    selection: ReviewRequest,
    expected: &str,
    now: NaiveDateTime,
    stop: Arc<AtomicBool>,
) -> Result<(Value, usize)> {
    match selection {
        ReviewRequest::Rulate(row) => rulate_recorded::run(store, &row, expected, stop),
        ReviewRequest::Boosty(row) => boosty_recorded::run(store, &row, expected, now, stop),
    }
}

fn terminal(status: &str, fingerprint: &str, total: usize, result: Value, saved: usize) -> Value {
    json!({"event":"finished","job_kind":"publication","status":status,
        "fingerprint":fingerprint,"total":total,"saved":saved,"result":result,
        "transport":"recorded","remote_requests":0,"production_authority":false,"worker_closed":true})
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
        "--events" => run_recorded(&args, read_request()?)?,
        _ => return Err("unsupported recorded publication mode".into()),
    };
    emit(&value)
}
