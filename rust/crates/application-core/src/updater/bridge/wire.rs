//! Bounded, typed status snapshots for the desktop process boundary.
use super::super::controller::UpdateStatus;
use super::super::manifest::Version;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum Command {
    Status,
    Check,
    Download,
    Cancel,
    Discard,
    PrepareRestart,
    Close,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    pub(super) protocol: u8,
    pub(super) id: u32,
    pub(super) op: Command,
}

pub(super) fn parse(line: &[u8], last: u32) -> Result<Request, String> {
    let request: Request = serde_json::from_slice(line).map_err(|_| "invalid update request")?;
    if request.protocol != 1 || request.id <= last || request.id > i32::MAX as u32 {
        return Err("invalid protocol or request id".into());
    }
    Ok(request)
}

#[derive(Serialize)]
pub(super) struct Response {
    protocol: u8,
    id: u32,
    ok: bool,
    closed: bool,
    channel_ready: bool,
    install_supported: bool,
    current_version: String,
    status: Value,
    error: Option<String>,
}

impl Response {
    pub(super) fn new(
        request: Request,
        current: Version,
        channel_ready: bool,
        status: UpdateStatus,
        result: Result<(), String>,
    ) -> Self {
        Self {
            protocol: 1,
            id: request.id,
            ok: result.is_ok(),
            closed: request.op == Command::Close,
            channel_ready,
            install_supported: super::super::portable::supported(),
            current_version: current.to_string(),
            status: snapshot(status),
            error: result.err(),
        }
    }
}

fn snapshot(status: UpdateStatus) -> Value {
    match status {
        UpdateStatus::Idle => json!({"state":"idle"}),
        UpdateStatus::Checking => json!({"state":"checking"}),
        UpdateStatus::Latest => json!({"state":"latest"}),
        UpdateStatus::Available { version, bytes } => {
            json!({"state":"available","version":version.to_string(),"bytes":bytes})
        }
        UpdateStatus::Downloading {
            version,
            done,
            total,
        } => {
            json!({"state":"downloading","version":version.to_string(),"done":done,"total":total})
        }
        UpdateStatus::Cancelling => json!({"state":"cancelling"}),
        UpdateStatus::Cancelled => json!({"state":"cancelled"}),
        UpdateStatus::Ready { version } => json!({"state":"ready","version":version.to_string()}),
        UpdateStatus::PackageClaimed { version } => {
            json!({"state":"package_claimed","version":version.to_string()})
        }
        UpdateStatus::Failed(error) => json!({"state":"failed","error":error}),
    }
}
