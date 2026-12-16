//! Explicit monitor probe or consented settlement using the existing writer.
#[path = "monitor/observation.rs"]
mod observation;
#[path = "monitor/settle.rs"]
mod settle;

use crate::workspace::rulate_job::request;
use fuul_application_core::desktop_job_wire::{acknowledge, emit};
use fuul_source_core::source_monitor as policy;
use fuul_storage_core::{
    project_store::{source_monitor, workspace_exchange::Scope},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    consent: String,
    now: i64,
    interval_hours: i64,
    #[serde(default)]
    expected: String,
}

fn probe(root: &Path, scope: Scope, req: &Request, before: &Value, now: &str) -> Result<()> {
    let book = observation::book(before)?;
    if !acknowledge("source_monitor_probe", 0, 1)? {
        return emit(&json!({"status":"CANCELLED","remote_requests":0,"persisted":false}));
    }
    let observation = observation::observe(book, before);
    if source_monitor::review(root, scope, now)? != *before {
        return Err("local monitor binding changed during probe".into());
    }
    if req.consent == "CHECK_AND_SAVE_APPROVED_SOURCE_MONITOR" {
        settle::run(
            root,
            scope,
            before,
            observation.map(|value| value.remote),
            req.now,
            req.interval_hours,
        )
    } else {
        observation::preview(
            scope,
            &req.expected,
            req.now,
            req.interval_hours,
            observation?,
        )
    }
}

pub(super) fn run(root: &Path, scope: Scope) -> Result<()> {
    let req: Request = request()?;
    let now = policy::utc_iso(req.now).ok_or("invalid monitor time")?;
    if !matches!(req.interval_hours, 1 | 3 | 6 | 12 | 24) {
        return Err("invalid monitor interval".into());
    }
    let before = source_monitor::review(root, scope, &now)?;
    match req.consent.as_str() {
        "REVIEW_LOCAL_SOURCE_MONITOR" if req.expected.is_empty() => emit(&before),
        "PROBE_APPROVED_SOURCE_MONITOR" | "CHECK_AND_SAVE_APPROVED_SOURCE_MONITOR"
            if before["fingerprint"] == req.expected =>
        {
            probe(root, scope, &req, &before, &now)
        }
        _ => Err("explicit fresh source monitor approval required".into()),
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Tick {
    consent: String,
    now: i64,
    interval_hours: i64,
    #[serde(default)]
    after: i64,
}

/// One catalog per tick. The owner acknowledges both network and commit.
/// Invalid local bindings are skipped, with a rotating cursor to avoid starvation.
pub(super) fn tick(root: &Path) -> Result<()> {
    let tick: Tick = request()?;
    if tick.consent != "RUN_ENABLED_SOURCE_MONITOR_TICK"
        || !matches!(tick.interval_hours, 1 | 3 | 6 | 12 | 24)
        || tick.after < 0
    {
        return Err("invalid source monitor tick".into());
    }
    let now = policy::utc_iso(tick.now).ok_or("invalid monitor time")?;
    let scopes = source_monitor::due_scopes(root, &now, tick.after)?;
    let mut cursor = tick.after;
    for scope in scopes {
        cursor = scope.source;
        let Ok(before) = source_monitor::review(root, scope, &now) else {
            continue;
        };
        if observation::book(&before).is_err() {
            continue;
        }
        emit(&json!({"event":"source_monitor_selected","cursor":cursor}))?;
        let req = Request {
            consent: "CHECK_AND_SAVE_APPROVED_SOURCE_MONITOR".into(),
            now: tick.now,
            interval_hours: tick.interval_hours,
            expected: before["fingerprint"]
                .as_str()
                .ok_or("missing fingerprint")?
                .into(),
        };
        return probe(root, scope, &req, &before, &now);
    }
    emit(&json!({"status":"IDLE","cursor":cursor,"persisted":false,"remote_requests":0}))
}
