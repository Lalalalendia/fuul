//! Explicit recorded lab runner; no ordinary workspace export or remote calls.
#[path = "rulate_recorded/erolate.rs"]
mod erolate;
pub(super) use erolate::run as run_erolate;
use super::{
    boosty_recorded,
    cli::{now, scope, Args, Request},
    rulate_recorded,
};
use chrono::NaiveDateTime;
use fuul_application_core::desktop_job_wire::acknowledge;
use fuul_storage_core::{
    project_store::{
        fixture_write::FixtureWriteSession, publication_review::ReviewRequest, ProjectStore,
    },
    Result,
};
use serde_json::{json, Value};
use std::{
    io::{self, BufRead, Read},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::SystemTime,
};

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

pub(super) fn run(args: &Args, request: Request) -> Result<Value> {
    let expected = request
        .expected
        .as_deref()
        .ok_or("missing approved fingerprint")?;
    if request.consent.as_deref() != Some("RUN_RECORDED_PUBLICATION_ONLY")
        || request.destination.is_some()
    {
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
        ReviewRequest::Rulate(row) => rulate_recorded::run(store, &row, expected, now, stop),
        ReviewRequest::Boosty(row) => boosty_recorded::run(store, &row, expected, now, stop),
    }
}

fn terminal(status: &str, fingerprint: &str, total: usize, result: Value, saved: usize) -> Value {
    json!({"event":"finished","job_kind":"publication","status":status,
        "fingerprint":fingerprint,"total":total,"saved":saved,"result":result,
        "transport":"recorded","remote_requests":0,"production_authority":false,"worker_closed":true})
}
