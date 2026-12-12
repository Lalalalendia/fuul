//! Derive the confirmed version from immutable retained-generation records.
//! The private local ledger detects accidental loss/inconsistency, not an
//! adversary who can replace the launcher, key, entire tree and history.
use super::super::manifest::{hex, Version};
use super::super::tree::{fingerprint, io, is_dir, ordinary, Result};
use super::journal::{self, Terminal};
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::Path;

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Initial {
    schema: u8,
    version: String,
    hash: String,
}

fn history(root: &Path) -> Result<Vec<(Version, journal::Plan)>> {
    let mut confirmed = Vec::new();
    for entry in fs::read_dir(root).map_err(io)? {
        let entry = entry.map_err(io)?;
        let name = entry.file_name();
        let Some(version) = name
            .to_str()
            .and_then(|name| name.strip_prefix(".fuul-history-"))
        else {
            continue;
        };
        let version = Version::parse(version)?;
        let path = entry.path();
        if !is_dir(&path)? {
            return Err("invalid update history directory".into());
        }
        let plan = journal::read(&path)?;
        if Version::parse(&plan.version)? != version {
            return Err("update history version mismatch".into());
        }
        match journal::terminal(&path, &plan)? {
            Some(Terminal::Confirmed) => confirmed.push((version, plan)),
            Some(Terminal::RolledBack) => {}
            None => return Err("unconfirmed update in archived history".into()),
        }
    }
    confirmed.sort_by_key(|entry| entry.0);
    Ok(confirmed)
}

pub(super) fn record_initial(root: &Path, version: Version) -> Result<()> {
    if ordinary(&root.join(".fuul-update"))?.is_some() || !history(root)?.is_empty() {
        return Err("initial installation has update history".into());
    }
    let initial = Initial {
        schema: 1,
        version: version.to_string(),
        hash: fingerprint(&root.join("current"))?,
    };
    let bytes = serde_json::to_vec(&initial).map_err(|error| error.to_string())?;
    journal::publish(root, "initial.json", &bytes)
}

pub(super) fn installed_version(root: &Path) -> Result<Version> {
    let initial: Initial =
        serde_json::from_slice(&journal::read_small(&root.join("initial.json"))?)
            .map_err(|error| error.to_string())?;
    if initial.schema != 1 || !hex(&initial.hash, 64) {
        return Err("invalid initial installation receipt".into());
    }
    let mut version = Version::parse(&initial.version)?;
    let mut hash = initial.hash;
    for (next, plan) in history(root)? {
        if next <= version
            || Version::parse(&plan.previous_version)? != version
            || plan.previous_hash != hash
        {
            return Err("discontinuous confirmed update history".into());
        }
        version = next;
        hash = plan.candidate_hash;
    }
    if fingerprint(&root.join("current"))? != hash {
        return Err("current tree does not match confirmed installation ledger".into());
    }
    Ok(version)
}
