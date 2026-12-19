//! Test-only write probe. Production desktop bridge remains query-only.
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, Result};
use serde_json::{json, Value};
use std::{
    io::{self, BufRead, Write},
    path::PathBuf,
};

fn main() -> Result<()> {
    let mut args = std::env::args_os().skip(1);
    let root = PathBuf::from(args.next().ok_or("expected disposable profile")?);
    let timestamp = args.next().ok_or("expected fixture timestamp")?;
    if args.next().is_some() || !root.is_absolute() {
        return Err("expected absolute disposable profile and timestamp".into());
    }
    let timestamp = timestamp.to_str().ok_or("invalid timestamp")?;
    let mut session = FixtureWriteSession::open(&root, timestamp)?;
    let stdout = io::stdout();
    let mut out = stdout.lock();
    writeln!(out, "{{\"ready\":true}}")?;
    out.flush()?;
    for line in io::stdin().lock().lines() {
        let line = line?;
        if line.len() > 4096 {
            return Err("command too large".into());
        }
        let input: Value = serde_json::from_str(&line)?;
        let result = match (
            input["op"].as_str(),
            input["account"].as_i64(),
            input["id"].as_i64(),
            input["pinned"].as_bool(),
        ) {
            (Some("pin"), Some(account), Some(id), Some(pinned)) => {
                session.set_pinned(account, id, pinned).is_ok()
            }
            _ => false,
        };
        writeln!(out, "{}", json!({"ok": result}))?;
        out.flush()?;
    }
    Ok(())
}
