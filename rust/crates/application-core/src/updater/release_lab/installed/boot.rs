//! Generation-bound startup receipt from the actual native Qt application.
use super::super::super::manifest::{Platform, Version};
use super::super::super::tree::{io, ordinary, sync_dir, Result};
use super::profile::Profile;
use ring::rand::{SecureRandom, SystemRandom};
use serde::Deserialize;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Receipt {
    schema: u8,
    nonce: String,
    version: String,
    ready: bool,
    reader_closed: bool,
    accounts: i32,
    projects: i32,
}

fn nonce() -> Result<String> {
    let mut bytes = [0u8; 16];
    SystemRandom::new()
        .fill(&mut bytes)
        .map_err(|_| "startup nonce unavailable")?;
    Ok(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
}

fn executable(directory: &Path, name: &str) -> Result<PathBuf> {
    let name = if cfg!(windows) {
        format!("{name}.exe")
    } else {
        name.to_owned()
    };
    let path = directory.join(name);
    if !ordinary(&path)?.is_some_and(|meta| meta.is_file() && meta.len() > 0) {
        return Err("missing installed native executable".into());
    }
    Ok(path)
}

fn wait(child: &mut Child) -> Result<()> {
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait().map_err(io)? {
            return if status.success() {
                Ok(())
            } else {
                Err(format!(
                    "HOLD: GUI exit {status} did not prove reader shutdown"
                ))
            };
        }
        if start.elapsed() >= Duration::from_secs(60) {
            // Kill only our direct child; uncertain descendants prevent any
            // automatic tree rename. Keep the durable pending marker.
            if child.kill().is_ok() {
                let _ = child.wait();
            }
            return Err("HOLD: GUI startup exceeded the time budget".into());
        }
        std::thread::sleep(Duration::from_millis(25));
    }
}

fn read_receipt(path: &Path, expected_nonce: &str, closed: bool) -> Result<Receipt> {
    if !ordinary(path)?.is_some_and(|meta| meta.is_file() && meta.len() <= 4096) {
        return Err("HOLD: startup receipt absent or oversized".into());
    }
    let mut bytes = Vec::new();
    File::open(path)
        .map_err(io)?
        .take(4097)
        .read_to_end(&mut bytes)
        .map_err(io)?;
    if bytes.len() > 4096 {
        return Err("oversized startup receipt".into());
    }
    let receipt: Receipt = serde_json::from_slice(&bytes).map_err(|error| error.to_string())?;
    if receipt.schema != 1 || receipt.nonce != expected_nonce || receipt.reader_closed != closed {
        return Err("HOLD: invalid startup identity or reader shutdown".into());
    }
    Ok(receipt)
}

fn create_ticket(pending: &Path, name: &str, token: &str) -> Result<()> {
    let path = pending.join(name);
    let mut ticket = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .map_err(io)?;
    ticket.write_all(token.as_bytes()).map_err(io)?;
    ticket.sync_all().map_err(io)?;
    sync_dir(pending)
}

fn start_gui(
    directory: &Path,
    database: &Path,
    receipt: &Path,
    token: &str,
    live: bool,
    offer: Option<Version>,
) -> Result<Child> {
    let platform = Platform::native().ok_or("unsupported installed platform")?;
    let gui = directory.join(platform.executable());
    let reader = executable(directory, "desktop_read_bridge")?;
    let updater = executable(directory, "fuul_update_bridge")?;
    if !ordinary(&gui)?.is_some_and(|meta| meta.is_file()) {
        return Err("missing installed FUUL GUI".into());
    }
    let mut command = Command::new(gui);
    if live {
        command.arg("--update-health-live");
    }
    if let Some(version) = offer {
        command
            .arg("--update-health-offer")
            .arg(version.to_string());
    }
    command
        .arg("--backend")
        .arg(reader)
        .arg("--database")
        .arg(database)
        .arg("--update-backend")
        .arg(updater)
        .arg("--update-health-probe")
        .arg(receipt)
        .arg("--update-health-nonce")
        .arg(token)
        .current_dir(directory)
        .env(
            "FULL_CYCLE_DATA_DIR",
            database.parent().ok_or("missing profile root")?,
        )
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::inherit())
        .spawn()
        .map_err(io)
}

pub(super) fn probe(
    root: &Path,
    directory: &Path,
    profile: &Profile,
    version: Version,
) -> Result<bool> {
    profile.unchanged()?;
    let pending = root.join(".fuul-boot-pending");
    fs::create_dir(&pending).map_err(io)?;
    sync_dir(root)?;
    let token = nonce()?;
    create_ticket(&pending, "admission", &token)?;
    let receipt_path = pending.join("receipt.json");
    let mut child = start_gui(
        directory,
        profile.database(),
        &receipt_path,
        &token,
        false,
        None,
    )?;
    wait(&mut child)?;
    let receipt = read_receipt(&receipt_path, &token, true)?;
    profile.unchanged()?;
    let healthy = healthy(&receipt, version)?;
    fs::remove_file(receipt_path).map_err(io)?;
    fs::remove_file(pending.join("admission")).map_err(io)?;
    fs::remove_dir(pending).map_err(io)?;
    sync_dir(root)?;
    Ok(healthy)
}

fn healthy(receipt: &Receipt, version: Version) -> Result<bool> {
    Ok(receipt.ready
        && receipt.accounts > 0
        && receipt.projects > 0
        && Version::parse(&receipt.version)? == version)
}

// Some(true) is a live healthy generation, Some(false) a valid but negative
// ready receipt, None a normally exited GUI that still needs a final receipt.
fn await_ready(
    child: &mut Child,
    path: &Path,
    token: &str,
    version: Version,
) -> Result<Option<bool>> {
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait().map_err(io)? {
            if status.success() {
                return Ok(None);
            }
            return Err(format!("HOLD: live GUI exited before admission: {status}"));
        }
        if ordinary(path)?.is_some() {
            return Ok(Some(healthy(&read_receipt(path, token, false)?, version)?));
        }
        if start.elapsed() >= Duration::from_secs(60) {
            return Err("HOLD: live GUI readiness timed out".into());
        }
        std::thread::sleep(Duration::from_millis(25));
    }
}

fn requested(pending: &Path, token: &str, offered: bool) -> Result<bool> {
    let path = pending.join("apply");
    let Some(meta) = ordinary(&path)? else {
        return Ok(false);
    };
    if !offered || !meta.is_file() || meta.len() != 32 {
        return Err("HOLD: unexpected update request".into());
    }
    let mut bytes = Vec::new();
    File::open(path)
        .map_err(io)?
        .take(33)
        .read_to_end(&mut bytes)
        .map_err(io)?;
    if bytes != token.as_bytes() {
        return Err("HOLD: update request identity mismatch".into());
    }
    Ok(true)
}

// A cooperative status observer may briefly hold a Windows file handle
// without FILE_SHARE_DELETE. Retry only sharing violations, only after the
// native GUI has proved clean exit. Never ignore a failed cleanup.
fn remove_closed(mut remove: impl FnMut() -> std::io::Result<()>) -> Result<()> {
    for attempt in 0..=40 {
        match remove() {
            Ok(()) => return Ok(()),
            Err(error) if cfg!(windows) && error.raw_os_error() == Some(32) && attempt < 40 => {
                std::thread::sleep(Duration::from_millis(50));
            }
            Err(error) => return Err(format!("HOLD: closed boot cleanup: {error}")),
        }
    }
    Err("HOLD: closed boot cleanup exhausted".into())
}

fn clean_session(pending: &Path, root: &Path) -> Result<()> {
    for name in [
        "admission",
        "continue",
        "reject",
        "confirmed-live",
        "ready.json",
        "receipt.json",
        "test-close",
        "test-update",
        "test-card",
        "card-closed.json",
        "apply",
    ] {
        let path = pending.join(name);
        if ordinary(&path)?.is_some() {
            remove_closed(|| fs::remove_file(&path))?;
        }
    }
    remove_closed(|| fs::remove_dir(pending))?;
    sync_dir(root)
}

fn finish_session(
    mut child: Child,
    pending: &Path,
    token: &str,
    profile: &Profile,
    version: Version,
    offered: bool,
) -> Result<bool> {
    if !child.wait().map_err(io)?.success() {
        return Err("HOLD: live GUI did not exit normally".into());
    }
    let receipt = read_receipt(&pending.join("receipt.json"), token, true)?;
    if !healthy(&receipt, version)? {
        return Err("HOLD: live GUI shutdown identity mismatch".into());
    }
    profile.unchanged()?;
    requested(pending, token, offered)
}

fn reject_session(
    mut child: Child,
    pending: &Path,
    token: &str,
    profile: &Profile,
    admission: Option<bool>,
) -> Result<()> {
    if admission == Some(false) {
        create_ticket(pending, "reject", token)?;
        wait(&mut child)?;
    }
    let receipt = read_receipt(&pending.join("receipt.json"), token, true)
        .map_err(|error| format!("HOLD: negative startup receipt: {error}"))?;
    if receipt.ready || requested(pending, token, false)? {
        return Err("HOLD: missing clean negative startup receipt".into());
    }
    profile
        .unchanged()
        .map_err(|error| format!("HOLD: rejected startup profile verification: {error}"))
}

/// Keep the stable install and profile leases until the same GUI and all
/// admitted readers close. None means a proved cold negative startup.
fn live_session(
    root: &Path,
    directory: &Path,
    profile: &Profile,
    version: Version,
    offer: Option<Version>,
    confirm: impl FnOnce(&Path, &str) -> Result<()>,
) -> Result<Option<bool>> {
    profile.unchanged()?;
    let pending = root.join(".fuul-boot-pending");
    fs::create_dir(&pending).map_err(io)?;
    sync_dir(root)?;
    let token = nonce()?;
    create_ticket(&pending, "admission", &token)?;
    let mut child = start_gui(
        directory,
        profile.database(),
        &pending.join("receipt.json"),
        &token,
        true,
        offer,
    )?;
    let admission = await_ready(&mut child, &pending.join("ready.json"), &token, version)?;
    let result = admit_session(
        child, &pending, &token, profile, version, offer, admission, confirm,
    )?;
    clean_session(&pending, root)?;
    Ok(result)
}

fn admit_session(
    child: Child,
    pending: &Path,
    token: &str,
    profile: &Profile,
    version: Version,
    offer: Option<Version>,
    admission: Option<bool>,
    confirm: impl FnOnce(&Path, &str) -> Result<()>,
) -> Result<Option<bool>> {
    if admission != Some(true) {
        reject_session(child, pending, token, profile, admission)?;
        return Ok(None);
    }
    profile.unchanged()?;
    // This callback cannot roll back a running tree. On failure retain the
    // pending guard; the GUI never receives permission to accept user input.
    confirm(pending, token)?;
    create_ticket(pending, "continue", token)?;
    Ok(Some(finish_session(
        child,
        pending,
        token,
        profile,
        version,
        offer.is_some(),
    )?))
}

pub(super) fn session(
    root: &Path,
    directory: &Path,
    profile: &Profile,
    version: Version,
    offer: Option<Version>,
) -> Result<bool> {
    live_session(root, directory, profile, version, offer, |_, _| Ok(()))?
        .ok_or_else(|| "confirmed generation refused live startup".into())
}

pub(super) fn candidate_session(
    root: &Path,
    directory: &Path,
    profile: &Profile,
    version: Version,
    confirm: impl FnOnce() -> Result<()>,
) -> Result<bool> {
    let session = live_session(root, directory, profile, version, None, |pending, token| {
        confirm()?;
        create_ticket(pending, "confirmed-live", token)
    })?;
    Ok(session.is_some())
}
