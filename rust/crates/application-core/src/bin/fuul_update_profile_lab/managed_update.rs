//! One closed managed source lease across a signed native fixture transaction.
//! The candidate GUI receives a verified standalone projection, never the source.
use super::{fence, metadata, scope};
use fuul_application_core::updater::{
    run_checkpointed_fixture, run_confirmed_fixture_session, Version,
};
use fuul_storage_core::{archive, snapshot, Result};
use serde_json::{json, Value};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use zip::ZipArchive;

const PROJECTION: &[u8] = b"FUUL read-only checkpoint projection v1\n";
const MAX_DB: u64 = 1024 * 1024 * 1024;

fn extract_projects(scope: &scope::Scope, target: &Path) -> Result<()> {
    let archive_path = metadata::archive(scope);
    let manifest = archive::verify_archive(&archive_path)?;
    let spec = manifest["databases"]
        .as_array()
        .ok_or("missing checkpoint inventory")?
        .iter()
        .find(|row| row["path"] == "projects.sqlite3")
        .ok_or("missing checkpoint projects database")?;
    let size = spec["size"].as_u64().ok_or("invalid checkpoint size")?;
    if size == 0 || size > MAX_DB {
        return Err("HOLD: projection database outside size budget".into());
    }
    let mut zip = ZipArchive::new(File::open(archive_path)?)?;
    let mut entry = zip.by_name("files/projects.sqlite3")?.take(size + 1);
    let mut output = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(target)?;
    if io::copy(&mut entry, &mut output)? != size {
        return Err("HOLD: projection database size differs".into());
    }
    output.sync_all()?;
    drop(output);
    let record = metadata::digest(target, MAX_DB)?;
    if record.size != size || spec["sha256"].as_str() != Some(record.sha256.as_str()) {
        return Err("HOLD: projection database digest differs".into());
    }
    snapshot::verify_closed_database(target)
}

fn retain_projection(root: &Path, target: &Path, version: Version) -> Result<()> {
    match fs::symlink_metadata(target) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
        Err(error) => return Err(error.into()),
        Ok(_) => {}
    }
    if !scope::ordinary(target)?.is_dir() || target.canonicalize()? != target {
        return Err("HOLD: projection root redirected".into());
    }
    let marker = target.join(".fuul-checkpoint-projection");
    let meta = scope::ordinary(&marker)?;
    if !meta.is_file() || meta.len() != PROJECTION.len() as u64 || fs::read(marker)? != PROJECTION {
        return Err("HOLD: refusing to replace a non-projection profile".into());
    }
    let retained = root.join(format!(".fuul-retained-projection-{version}"));
    match fs::symlink_metadata(&retained) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
        Ok(_) => return Err("HOLD: prior projection evidence exists".into()),
    }
    fs::rename(target, retained)?;
    Ok(())
}

fn project(scope: &scope::Scope, version: Version) -> Result<()> {
    metadata::verify_live(scope)?;
    let stage = scope
        .install
        .join(format!(".fuul-next-projection-{version}"));
    let target = scope.install.join("fuul-native-profile");
    fs::create_dir(&stage)?;
    extract_projects(scope, &stage.join("projects.sqlite3"))?;
    fs::write(stage.join(".fuul-test-profile"), b"disposable\n")?;
    fs::write(stage.join(".fuul-checkpoint-projection"), PROJECTION)?;
    retain_projection(&scope.install, &target, version)?;
    fs::rename(stage, target)?;
    #[cfg(unix)]
    File::open(&scope.install)?.sync_all()?;
    Ok(())
}

pub(super) fn run(
    scope: &scope::Scope,
    op: &str,
    version: Version,
    interrupt_release: bool,
    checkpoint: impl FnOnce(&scope::Scope) -> Result<Value>,
) -> Result<Value> {
    scope.validate_backup_paths()?;
    let before = metadata::database_records(scope)?;
    let mut receipt = Value::Null;
    let outcome = run_checkpointed_fixture(
        &scope.install,
        op,
        version,
        || {
            receipt = checkpoint(scope).map_err(|error| error.to_string())?;
            fence::begin(scope, version, &before).map_err(|error| error.to_string())?;
            project(scope, version).map_err(|error| error.to_string())
        },
        |outcome| {
            fence::complete(scope, version, outcome, interrupt_release)
                .map_err(|error| error.to_string())
        },
    );
    if metadata::database_records(scope)? != before {
        return Err("HOLD: managed source database bytes changed".into());
    }
    let outcome = outcome?;
    metadata::verify_live(scope)?;
    Ok(json!({
        "outcome":outcome["outcome"], "version":outcome["version"],
        "installation":outcome, "checkpoint":receipt,
        "source_unchanged":true, "startup_projection":true,
        "production_authority":false
    }))
}

fn installed_executable(directory: &Path, name: &str) -> Result<PathBuf> {
    let filename = if cfg!(windows) {
        format!("{name}.exe")
    } else {
        name.to_owned()
    };
    let path = directory.join(filename);
    if !scope::ordinary(&path)?.is_file() {
        return Err("HOLD: missing installed session executable".into());
    }
    Ok(path)
}

fn desktop(scope: &scope::Scope, directory: &Path, card_test: bool) -> Result<()> {
    let gui = installed_executable(directory, "fuul")?;
    let bridge = installed_executable(directory, "desktop_read_bridge")?;
    let database = scope.data.join("projects.sqlite3");
    let mut command = Command::new(gui);
    command
        .arg("--backend")
        .arg(bridge)
        .arg("--database")
        .arg(&database)
        .arg("--managed-disposable-profile")
        .env("FULL_CYCLE_DATA_DIR", &scope.data)
        .current_dir(directory)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::inherit());
    if card_test {
        let evidence = scope.install.join("managed-card-evidence");
        fs::create_dir(&evidence)?;
        command.arg("--card-write-test").arg(evidence);
    }
    if !command.status()?.success() {
        return Err("HOLD: installed managed desktop did not exit normally".into());
    }
    Ok(())
}

pub(super) fn run_session(
    scope: &mut scope::Scope,
    version: Version,
    card_test: bool,
) -> Result<Value> {
    scope.validate_backup_paths()?;
    metadata::database_records(scope)?;
    let install = scope.install.clone();
    run_confirmed_fixture_session(&install, version, |directory| {
        scope
            .desktop_session(|scope| desktop(scope, directory, card_test))
            .map_err(|error| error.to_string())?;
        metadata::database_records(scope).map_err(|error| error.to_string())?;
        Ok(())
    })?;
    Ok(json!({
        "outcome":"managed_session_closed", "version":version.to_string(),
        "writable_fixture":true, "production_authority":false
    }))
}
