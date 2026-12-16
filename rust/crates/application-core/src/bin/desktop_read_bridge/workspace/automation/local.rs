//! Durable queue management never launches Chrome or makes provider requests.
use crate::workspace::rulate_job::request;
use fuul_application_core::desktop_job_wire::emit;
use fuul_storage_core::{
    project_store::{automation_queue as queue, fixture_write::FixtureWriteSession},
    Result,
};
use serde::Deserialize;
use serde_json::json;
use std::{path::Path, time::SystemTime};

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Status,
    Preview {
        selection: queue::QueueRequest,
    },
    Save {
        selection: queue::QueueRequest,
        expected: String,
        consent: String,
    },
    Cancel {
        run: i64,
        consent: String,
    },
    History {
        run: Option<i64>,
    },
    PrepareTranslation {
        run: i64,
        expected: String,
    },
}

fn writer(root: &Path) -> Result<FixtureWriteSession> {
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    FixtureWriteSession::open(root, &timestamp)
}

fn scope(selection: &queue::QueueRequest, owner: i64) -> Result<()> {
    if selection.account != owner {
        return Err("automation queue outside selected account".into());
    }
    selection.validate()
}

fn save(
    root: &Path,
    owner: i64,
    selection: queue::QueueRequest,
    expected: &str,
    consent: &str,
) -> Result<()> {
    scope(&selection, owner)?;
    if consent != "SAVE_NATIVE_AUTO_QUEUE_ONLY" {
        return Err("explicit local automation consent required".into());
    }
    let mut writer = writer(root)?;
    queue::require_no_retained_batch(&root.join("projects.sqlite3"))?;
    let id = queue::save(writer.workspace_publication_store()?, &selection, expected)?;
    drop(writer);
    emit(&json!({"status":"SAVED","run":id,"remote_requests":0}))
}

fn cancel(root: &Path, owner: i64, run: i64, consent: &str) -> Result<()> {
    if consent != "CANCEL_NATIVE_AUTO_QUEUE_ONLY" {
        return Err("explicit queue cancellation required".into());
    }
    let mut writer = writer(root)?;
    queue::require_no_retained_batch(&root.join("projects.sqlite3"))?;
    let store = writer.workspace_publication_store()?;
    let state = queue::active_queue(store, owner)?.ok_or("no native queue")?;
    if state.id != run {
        return Err("active queue changed".into());
    }
    store.append_automation_event(
        run,
        0,
        "cancelled",
        0,
        "info",
        "Queue cancelled; confirmed chapters retained",
    )?;
    store.finish_automation_run(run, true)?;
    drop(writer);
    emit(&json!({"status":"CANCELLED","run":run,"remote_requests":0}))
}

pub(super) fn run(root: &Path, owner: i64) -> Result<()> {
    let db = root.join("projects.sqlite3");
    match request::<Request>()? {
        Request::Status => emit(&queue::read_status(&db, owner)?),
        Request::History { run } => emit(&queue::history(&db, owner, run)?),
        Request::PrepareTranslation { run, expected } => {
            emit(&queue::prepare_translation(&db, owner, run, &expected)?)
        }
        Request::Preview { selection } => {
            scope(&selection, owner)?;
            emit(&queue::preview(&db, &selection)?)
        }
        Request::Save {
            selection,
            expected,
            consent,
        } => save(root, owner, selection, &expected, &consent),
        Request::Cancel { run, consent } => cancel(root, owner, run, &consent),
    }
}
