//! Immutable, synced plan plus one terminal marker. Paths are derived locally;
//! recovery uses physical evidence to handle a crash between directory renames.
use super::super::manifest::{hex, Version};
use super::super::tree::{io, ordinary, sync_dir, Result};
use super::super::trust::digest;
use serde::{Deserialize, Serialize};
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::path::Path;

const MAX_JOURNAL: u64 = 8192;

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Plan {
    pub(super) schema: u8,
    pub(super) version: String,
    pub(super) previous_version: String,
    pub(super) previous_hash: String,
    pub(super) candidate_hash: String,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Envelope {
    plan: Plan,
    sha256: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Terminal {
    Confirmed,
    RolledBack,
}

impl Terminal {
    fn filename(self) -> &'static str {
        match self {
            Self::Confirmed => "confirmed",
            Self::RolledBack => "rolled-back",
        }
    }
}

fn json<T: Serialize>(value: &T) -> Result<Vec<u8>> {
    serde_json::to_vec(value).map_err(|error| error.to_string())
}

fn plan_hash(plan: &Plan) -> Result<String> {
    Ok(digest(&json(plan)?))
}

pub(super) fn read_small(path: &Path) -> Result<Vec<u8>> {
    if !ordinary(path)?.is_some_and(|meta| meta.is_file() && meta.len() <= MAX_JOURNAL) {
        return Err("missing or oversized update journal record".into());
    }
    let mut bytes = Vec::new();
    fs::File::open(path)
        .map_err(io)?
        .take(MAX_JOURNAL + 1)
        .read_to_end(&mut bytes)
        .map_err(io)?;
    if bytes.is_empty() || bytes.len() as u64 > MAX_JOURNAL {
        return Err("invalid update journal record size".into());
    }
    Ok(bytes)
}

pub(super) fn publish(directory: &Path, name: &str, data: &[u8]) -> Result<()> {
    let next = directory.join(format!("{name}.next"));
    let destination = directory.join(name);
    if ordinary(&destination)?.is_some() || ordinary(&next)?.is_some() {
        return Err("ambiguous existing journal record".into());
    }
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&next)
        .map_err(io)?;
    file.write_all(data).map_err(io)?;
    file.sync_all().map_err(io)?;
    drop(file);
    fs::rename(next, destination).map_err(io)?;
    sync_dir(directory)
}

pub(super) fn write(directory: &Path, plan: &Plan) -> Result<()> {
    let bytes = serde_json::json!({"plan":plan,"sha256":plan_hash(plan)?});
    publish(directory, "plan.json", &json(&bytes)?)
}

pub(super) fn read(directory: &Path) -> Result<Plan> {
    let bytes = read_small(&directory.join("plan.json"))?;
    let envelope: Envelope = serde_json::from_slice(&bytes).map_err(|error| error.to_string())?;
    let plan = envelope.plan;
    if plan.schema != 1
        || !hex(&plan.previous_hash, 64)
        || !hex(&plan.candidate_hash, 64)
        || Version::parse(&plan.version)? <= Version::parse(&plan.previous_version)?
        || plan_hash(&plan)? != envelope.sha256
    {
        return Err("invalid immutable update plan".into());
    }
    Ok(plan)
}

pub(super) fn terminal(directory: &Path, plan: &Plan) -> Result<Option<Terminal>> {
    let mut state = None;
    for terminal in [Terminal::Confirmed, Terminal::RolledBack] {
        let path = directory.join(terminal.filename());
        if ordinary(&path)?.is_none() {
            continue;
        }
        if state.is_some() || read_small(&path)? != plan_hash(plan)?.as_bytes() {
            return Err("ambiguous or invalid terminal update record".into());
        }
        state = Some(terminal);
    }
    Ok(state)
}

pub(super) fn mark(directory: &Path, plan: &Plan, terminal: Terminal) -> Result<()> {
    if self::terminal(directory, plan)?.is_some() {
        return Err("terminal update already recorded".into());
    }
    // A prior interrupted terminal write is never a confirmation.
    let next = directory.join(format!("{}.next", terminal.filename()));
    if ordinary(&next)?.is_some() {
        return Err("incomplete terminal marker; retain for manual inspection".into());
    }
    publish(directory, terminal.filename(), plan_hash(plan)?.as_bytes())
}
