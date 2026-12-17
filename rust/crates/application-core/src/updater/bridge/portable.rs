//! Side-by-side portable updates; original executables and user data remain
//! outside the new generation. A compiled publisher pin is mandatory.
mod layout;
mod probe;

use super::super::manifest::{Platform, Version};
use super::super::tree::{io, Result};
use super::super::trust::{channel_ready, VerifiedPackage, PUBLISHER_KEY};
use layout::Layout;
use std::path::{Path, PathBuf};

fn authority() -> Result<(&'static [u8; 32], Platform)> {
    if !channel_ready() {
        return Err("HOLD: stable FUUL publisher/channel not activated".into());
    }
    Ok((
        PUBLISHER_KEY.as_ref().ok_or("publisher key missing")?,
        Platform::native().ok_or("unsupported platform")?,
    ))
}

fn anchor() -> Result<PathBuf> {
    let exe = std::env::current_exe().map_err(io)?;
    layout::anchor(&exe)
}

pub(super) fn ensure_supported() -> Result<()> {
    let (_, platform) = authority()?;
    layout::check_root(&anchor()?, platform)
}

pub(super) fn supported() -> bool {
    ensure_supported().is_ok()
}

pub(super) fn prepare_for_restart(package: &VerifiedPackage, current: Version) -> Result<()> {
    let (key, platform) = authority()?;
    let root = anchor()?;
    let install = Layout::open(&root, platform, true)?.ok_or("update layout unavailable")?;
    install.prepare(key, package, current)?;
    Ok(())
}

/// On the next ordinary launch, before opening a writable profile, verify
/// the complete signed candidate, perform a read-only GUI health check and
/// record a monotonic floor. No automatic data rollback or schema changes.
pub fn prepared_launch(profile: &Path, current: Version) -> Result<Option<PathBuf>> {
    if !channel_ready() {
        return Ok(None);
    }
    let (key, platform) = authority()?;
    let root = anchor()?;
    let Some(install) = Layout::open(&root, platform, false)? else {
        return Ok(None);
    };
    let candidate = match install.select(key, current) {
        Ok(Some(candidate)) => candidate,
        Ok(None) => return Ok(None),
        Err(error) => return fallback(&install, key, current, profile, platform, error),
    };
    if let Err(error) = probe::check(&candidate.app, profile, platform) {
        return fallback(&install, key, current, profile, platform, error);
    }
    install.confirm(&candidate)?;
    Ok(Some(candidate.app.join(platform.executable())))
}

fn fallback(
    install: &Layout,
    key: &[u8; 32],
    current: Version,
    profile: &Path,
    platform: Platform,
    error: String,
) -> Result<Option<PathBuf>> {
    if let Some(confirmed) = install.confirmed_newer(key, current)? {
        probe::check(&confirmed.app, profile, platform)?;
        eprintln!("New update rejected; confirmed generation retained: {error}");
        Ok(Some(confirmed.app.join(platform.executable())))
    } else {
        eprintln!("Prepared update not admitted; current generation retained: {error}");
        Ok(None)
    }
}

#[cfg(test)]
pub(crate) mod fixture_access {
    pub(crate) use super::layout::{anchor, Layout};
}
