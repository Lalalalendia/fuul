//! M10G: independently runnable, signed native installation lab.
//! This is an explicit disposable/read-only root, not production authority.
use super::super::archive::stage;
use super::super::manifest::Version;
use super::super::offline_release::read_offline_package;
use super::super::transaction::{FixtureInstall, Recovery};
use super::super::tree::{io, is_dir, ordinary, sync_dir, verify_signed, Result};
use super::super::trust::VerifiedPackage;
use serde_json::{json, Value};
use std::fs;
use std::path::Path;

mod boot;
mod profile;

use profile::Profile;

fn release(root: &Path, version: Version, current: Version) -> Result<VerifiedPackage> {
    let releases = root.join("releases");
    if !is_dir(&releases)? {
        return Err("missing fixture releases".into());
    }
    let package = read_offline_package(
        &releases.join(version.to_string()),
        &root.join("publisher.raw"),
        current,
        current,
    )?;
    if package.offer().version() != version {
        return Err("release directory and signed version differ".into());
    }
    Ok(package)
}

fn zero() -> Version {
    Version::parse("0.0.0").expect("fixed version")
}

fn verified_current(root: &Path, install: &FixtureInstall) -> Result<Version> {
    let version = install.installed_version()?;
    let package = release(root, version, zero())?;
    verify_signed(&install.current(), &package.offer().artifact().files)?;
    Ok(version)
}

fn empty_install(root: &Path) -> Result<()> {
    for name in [
        "current",
        "initial.json",
        "initial.json.next",
        ".fuul-update",
    ] {
        if ordinary(&root.join(name))?.is_some() {
            return Err("fixture installation already exists or is incomplete".into());
        }
    }
    Ok(())
}

fn initial(
    root: &Path,
    install: &FixtureInstall,
    profile: &Profile,
    package: &VerifiedPackage,
) -> Result<Value> {
    empty_install(root)?;
    let version = package.offer().version();
    profile.backup(root, version)?;
    let staged = stage(package, root)?;
    let current = install.current();
    fs::rename(staged.directory(), &current).map_err(io)?;
    sync_dir(root)?;
    if !boot::probe(root, &current, profile, version)? {
        return Err("initial executable failed its generation-bound startup; HOLD".into());
    }
    verify_signed(&current, &package.offer().artifact().files)?;
    install.record_initial(version)?;
    Ok(json!({"outcome":"installed","version":version.to_string(),"production_authority":false}))
}

fn update(
    root: &Path,
    install: &FixtureInstall,
    profile: &Profile,
    version: Version,
) -> Result<Value> {
    let current = verified_current(root, install)?;
    if version <= current {
        return Err("candidate is not newer than the confirmed local version floor".into());
    }
    let package = release(root, version, current)?;
    apply_admitted(root, install, profile, current, &package)
}

fn apply_admitted(
    root: &Path,
    install: &FixtureInstall,
    profile: &Profile,
    current: Version,
    package: &VerifiedPackage,
) -> Result<Value> {
    let version = package.offer().version();
    activate(root, install, profile, current, package)?;
    // Only a completed probe with joined reader permits rollback on a
    // negative receipt. A crash/timeout leaves the pending marker and HOLD.
    let healthy = boot::probe(root, &install.current(), profile, version)?;
    let outcome = install.finish_fixture(|_, _| {
        if healthy {
            Ok(())
        } else {
            Err("generation startup refused".into())
        }
    })?;
    let actual = verified_current(root, install)?;
    if outcome == Recovery::RolledBack && !boot::probe(root, &install.current(), profile, actual)? {
        return Err("retained version failed startup after rollback".into());
    }
    profile.unchanged()?;
    Ok(json!({
        "outcome": format!("{outcome:?}"),
        "version":actual.to_string(),
        "production_authority":false
    }))
}

fn activate(
    root: &Path,
    install: &FixtureInstall,
    profile: &Profile,
    current: Version,
    package: &VerifiedPackage,
) -> Result<()> {
    profile.backup(root, package.offer().version())?;
    install.prepare(current, package)?;
    install.retain()?;
    install.activate()
}

fn run_session(root: &Path, install: &FixtureInstall, profile: &Profile) -> Result<Value> {
    let version = verified_current(root, install)?;
    boot::session(root, &install.current(), profile, version, None)?;
    Ok(
        json!({"outcome":"session_closed","version":version.to_string(),"production_authority":false}),
    )
}

// Admit the exact signed package before offering it. Keep the sealed package
// in the supervisor; the GUI never receives an install path or package bytes.
fn run_prepared(
    root: &Path,
    install: &FixtureInstall,
    profile: &Profile,
    candidate: Version,
) -> Result<Value> {
    let current = verified_current(root, install)?;
    let package = release(root, candidate, current)?;
    if !boot::session(root, &install.current(), profile, current, Some(candidate))? {
        return Ok(
            json!({"outcome":"unchanged","version":current.to_string(),"production_authority":false}),
        );
    }
    if verified_current(root, install)? != current {
        return Err("HOLD: confirmed generation changed during the session".into());
    }
    apply_live(root, install, profile, current, &package)
}

// No preflight GUI on the interactive path. The exact window that submits
// the ready receipt is admitted only after the immutable journal is confirmed.
fn apply_live(
    root: &Path,
    install: &FixtureInstall,
    profile: &Profile,
    current: Version,
    package: &VerifiedPackage,
) -> Result<Value> {
    let candidate = package.offer().version();
    activate(root, install, profile, current, package)?;
    let admitted = boot::candidate_session(root, &install.current(), profile, candidate, || {
        install.confirm_live(candidate)
    })?;
    let outcome = if admitted {
        Recovery::Confirmed
    } else {
        // Only a nonce-bound negative receipt AND joined GUI/readers permit
        // this cold rollback. An ambiguous startup returns Err above.
        let outcome = install.finish_fixture(|_, _| Err("live generation refused".into()))?;
        if outcome != Recovery::RolledBack {
            return Err("HOLD: expected rollback after clean live rejection".into());
        }
        run_session(root, install, profile)?;
        outcome
    };
    let actual = verified_current(root, install)?;
    profile.unchanged()?;
    Ok(json!({
        "outcome": format!("{outcome:?}"),
        "version":actual.to_string(),
        "session_closed":true,
        "production_authority":false
    }))
}

fn require_idle(root: &Path) -> Result<()> {
    for marker in [
        ".fuul-boot-pending",
        ".fuul-update",
        ".fuul-managed-session",
    ] {
        if ordinary(&root.join(marker))?.is_some() {
            return Err("HOLD: unresolved fixture installation or session".into());
        }
    }
    Ok(())
}

fn admit_legacy(root: &Path) -> Result<()> {
    if ordinary(&root.join(".fuul-writable-install"))?.is_some() {
        return Err("HOLD: managed fixture requires checkpointed supervisor".into());
    }
    if ordinary(&root.join(".fuul-boot-pending"))?.is_some()
        || ordinary(&root.join(".fuul-managed-session"))?.is_some()
    {
        return Err("HOLD: previous startup did not prove process quiescence".into());
    }
    Ok(())
}

/// Root and profile must already be deliberately marked disposable. The
/// operator supplies signed releases under fixed local paths; no arbitrary
/// production executable, database, network URL, or restart authority.
pub fn run_installed_lab(root: &Path, op: &str, version: Option<Version>) -> Result<Value> {
    let install = FixtureInstall::open(root)?;
    let root = root.canonicalize().map_err(io)?;
    admit_legacy(&root)?;
    let profile = Profile::open(&root)?;
    if op != "install" {
        install.recover()?;
    }
    dispatch_installed(&root, &install, &profile, op, version)
}

fn dispatch_installed(
    root: &Path,
    install: &FixtureInstall,
    profile: &Profile,
    op: &str,
    version: Option<Version>,
) -> Result<Value> {
    match (op, version) {
        ("install", Some(version)) => {
            let package = release(root, version, zero())?;
            initial(root, install, profile, &package)
        }
        ("update", Some(version)) => update(root, install, profile, version),
        ("run", None) => run_session(root, install, profile),
        ("run-update", Some(version)) => run_prepared(root, install, profile, version),
        ("update-run", Some(version)) => {
            let current = verified_current(root, install)?;
            let package = release(root, version, current)?;
            apply_live(root, install, profile, current, &package)
        }
        ("probe", None) => {
            let version = verified_current(root, install)?;
            if !boot::probe(root, &install.current(), profile, version)? {
                return Err("confirmed generation startup refused".into());
            }
            Ok(
                json!({"outcome":"ready","version":version.to_string(),"production_authority":false}),
            )
        }
        _ => Err("unsupported disposable installation operation".into()),
    }
}

/// Compose an already-held, disposable managed-profile checkpoint with the
/// native fixture installation lease. The callback may materialize only a
/// read-only startup copy, not a writable GUI or production profile. The
/// caller retains its source leases until this function returns.
pub fn run_checkpointed_fixture(
    root: &Path,
    op: &str,
    version: Version,
    checkpoint: impl FnOnce() -> Result<()>,
    complete: impl FnOnce(&Value) -> Result<()>,
) -> Result<Value> {
    let install = FixtureInstall::open(root)?;
    let root = root.canonicalize().map_err(io)?;
    require_idle(&root)?;
    let current = match op {
        "checkpoint-install" => {
            empty_install(&root)?;
            zero()
        }
        "checkpoint-update" => verified_current(&root, &install)?,
        _ => return Err("unsupported checkpointed fixture operation".into()),
    };
    if version <= current {
        return Err("candidate is not newer than the confirmed local version floor".into());
    }
    let package = release(&root, version, current)?;
    checkpoint()?;
    let profile = Profile::open(&root)?;
    let outcome = if op == "checkpoint-install" {
        initial(&root, &install, &profile, &package)?
    } else {
        apply_live(&root, &install, &profile, current, &package)?
    };
    complete(&outcome)?;
    Ok(outcome)
}

/// Reconcile only an already completed fixture. Never resume or roll back
/// an unresolved native process or installation here.
pub fn finalize_checkpointed_fixture(
    root: &Path,
    expected: Version,
    finalize: impl FnOnce() -> Result<()>,
) -> Result<()> {
    let install = FixtureInstall::open(root)?;
    let root = root.canonicalize().map_err(io)?;
    require_idle(&root)?;
    if verified_current(&root, &install)? != expected {
        return Err("HOLD: completed generation differs from release receipt".into());
    }
    finalize()
}

/// Run only the signed confirmed generation while the install lock remains
/// held. The caller owns the source coordinator and transfers the common
/// profile leases to the existing managed desktop authority. No update
/// recovery or new activation is allowed after an uncertain session exit.
pub fn run_confirmed_fixture_session(
    root: &Path,
    expected: Version,
    run: impl FnOnce(&Path) -> Result<()>,
) -> Result<()> {
    let install = FixtureInstall::open(root)?;
    let root = root.canonicalize().map_err(io)?;
    if !ordinary(&root.join(".fuul-writable-install"))?.is_some_and(|meta| meta.is_file()) {
        return Err("HOLD: managed writable fixture marker required".into());
    }
    require_idle(&root)?;
    if verified_current(&root, &install)? != expected {
        return Err("HOLD: requested generation is not confirmed".into());
    }
    let guard = root.join(".fuul-managed-session");
    fs::create_dir(&guard).map_err(io)?;
    sync_dir(&root)?;
    run(&install.current())?;
    if verified_current(&root, &install)? != expected {
        return Err("HOLD: installed generation changed during managed session".into());
    }
    fs::remove_dir(&guard).map_err(io)?;
    sync_dir(&root)
}
