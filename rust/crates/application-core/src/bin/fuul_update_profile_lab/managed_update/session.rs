//! Explicit recorded worker configuration for a confirmed disposable desktop.
use super::super::scope::{self, Scope};
use fuul_storage_core::Result;
use serde::Deserialize;
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

const MAX_PLAN: u64 = 4096;

#[derive(Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Translation {
    None,
    Single,
    Batch,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Workers {
    schema: u8,
    translation: Translation,
    publication: bool,
    collection_origin: Option<String>,
}

pub(super) enum Plan {
    Plain,
    CardTest,
    Workers(Workers),
}

fn bounded(path: &Path, limit: u64) -> Result<Vec<u8>> {
    let meta = scope::ordinary(path)?;
    if !meta.is_file() || meta.len() == 0 || meta.len() > limit {
        return Err("HOLD: invalid worker plan or prerequisite size".into());
    }
    let mut bytes = Vec::new();
    File::open(path)?.take(limit + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 != meta.len() {
        return Err("HOLD: worker plan changed during read".into());
    }
    Ok(bytes)
}

fn loopback(value: &str) -> bool {
    let Some(port) = value.strip_prefix("http://127.0.0.1:") else {
        return false;
    };
    port.parse::<u16>()
        .is_ok_and(|number| number != 0 && number.to_string() == port)
}

fn parse(bytes: &[u8]) -> Result<Workers> {
    let workers: Workers = serde_json::from_slice(bytes)?;
    if workers.schema != 1
        || workers
            .collection_origin
            .as_deref()
            .is_some_and(|origin| !loopback(origin))
        || (workers.translation == Translation::None
            && !workers.publication
            && workers.collection_origin.is_none())
    {
        return Err("HOLD: invalid or empty recorded worker session".into());
    }
    Ok(workers)
}

fn cache(scope: &Scope) -> Result<PathBuf> {
    let path = scope
        .install
        .parent()
        .ok_or("missing twin root")?
        .join("browser-cache");
    if !scope::ordinary(&path)?.is_dir() || path.canonicalize()? != path {
        return Err("HOLD: explicit ordinary browser cache required".into());
    }
    Ok(path)
}

fn prerequisites(scope: &Scope, workers: &Workers) -> Result<()> {
    match workers.translation {
        Translation::None => {}
        Translation::Single => {
            bounded(
                &scope.data.join(".fuul-translation-replay.json"),
                1024 * 1024,
            )?;
        }
        Translation::Batch => {
            bounded(
                &scope.data.join(".fuul-translation-batch.json"),
                4 * 1024 * 1024,
            )?;
        }
    }
    if workers.publication
        && bounded(&scope.data.join(".fuul-publication-lab"), 26)? != b"recorded-publication-only\n"
    {
        return Err("HOLD: recorded publication marker required".into());
    }
    if workers.collection_origin.is_some() {
        cache(scope)?;
    }
    Ok(())
}

pub(super) fn prepare(scope: &Scope, op: &str) -> Result<Plan> {
    match op {
        "checkpoint-run" => Ok(Plan::Plain),
        "checkpoint-card-test" => Ok(Plan::CardTest),
        "checkpoint-run-workers" => {
            let bytes = bounded(
                &scope.data.join(".fuul-managed-worker-session.json"),
                MAX_PLAN,
            )?;
            let workers = parse(&bytes)?;
            prerequisites(scope, &workers)?;
            Ok(Plan::Workers(workers))
        }
        _ => Err("HOLD: unsupported desktop session".into()),
    }
}

fn executable(directory: &Path, name: &str) -> Result<PathBuf> {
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

fn collection(command: &mut Command, scope: &Scope, directory: &Path, origin: &str) -> Result<()> {
    let browser = directory.join("browser");
    let driver = browser.join("driver");
    if !scope::ordinary(&driver)?.is_dir() {
        return Err("HOLD: missing installed browser driver".into());
    }
    executable(&driver, "node")?;
    if !scope::ordinary(&driver.join("package/cli.js"))?.is_file() {
        return Err("HOLD: missing installed Playwright CLI".into());
    }
    command
        .arg("--collection-executor")
        .arg(executable(directory, "fuul_collect_source")?)
        .arg("--collection-worker")
        .arg(executable(&browser, "fuul-browser-spike")?)
        .arg("--collection-origin")
        .arg(origin)
        .env("PLAYWRIGHT_DRIVER_PATH", driver)
        .env("PLAYWRIGHT_BROWSERS_PATH", cache(scope)?);
    Ok(())
}

fn add_workers(
    command: &mut Command,
    scope: &Scope,
    directory: &Path,
    workers: &Workers,
) -> Result<()> {
    match workers.translation {
        Translation::None => {}
        Translation::Single => {
            command
                .arg("--translation-executor")
                .arg(executable(directory, "fuul_translate_source")?);
        }
        Translation::Batch => {
            command
                .arg("--translation-batch-executor")
                .arg(executable(directory, "fuul_translate_batch")?);
        }
    }
    if workers.publication {
        command
            .arg("--publication-lab-executor")
            .arg(executable(directory, "fuul_publication_lab")?);
    }
    if let Some(origin) = workers.collection_origin.as_deref() {
        collection(command, scope, directory, origin)?;
    }
    Ok(())
}

pub(super) fn desktop(scope: &Scope, directory: &Path, plan: &Plan) -> Result<()> {
    let gui = executable(directory, "fuul")?;
    let bridge = executable(directory, "desktop_read_bridge")?;
    let mut command = Command::new(gui);
    command
        .arg("--backend")
        .arg(bridge)
        .arg("--database")
        .arg(scope.data.join("projects.sqlite3"))
        .arg("--managed-disposable-profile")
        .env("FULL_CYCLE_DATA_DIR", &scope.data)
        .current_dir(directory)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::inherit());
    for name in [
        "PLAYWRIGHT_DRIVER_PATH",
        "PLAYWRIGHT_NODE_EXE",
        "PLAYWRIGHT_CLI_JS",
        "PLAYWRIGHT_BROWSERS_PATH",
        "NODE_OPTIONS",
        "NODE_PATH",
    ] {
        command.env_remove(name);
    }
    match plan {
        Plan::Plain => {}
        Plan::CardTest => {
            let evidence = scope.install.join("managed-card-evidence");
            fs::create_dir(&evidence)?;
            command.arg("--card-write-test").arg(evidence);
        }
        Plan::Workers(workers) => add_workers(&mut command, scope, directory, workers)?,
    }
    if !command.status()?.success() {
        return Err("HOLD: installed managed desktop did not exit normally".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{loopback, parse};

    #[test]
    fn only_canonical_loopback() {
        for origin in ["http://127.0.0.1:1", "http://127.0.0.1:65535"] {
            assert!(loopback(origin));
        }
        for origin in [
            "https://127.0.0.1:1",
            "http://localhost:1",
            "http://127.0.0.1:0",
            "http://127.0.0.1:01",
            "http://127.0.0.1:65536",
            "http://127.0.0.1:1/",
            "http://127.0.0.1:1@outside.test",
        ] {
            assert!(!loopback(origin));
        }
    }

    #[test]
    fn explicit_recorded_modes_only() {
        assert!(parse(br#"{"schema":1,"translation":"batch","publication":true,"collection_origin":"http://127.0.0.1:80"}"#).is_ok());
        assert!(parse(br#"{"schema":1,"translation":"single","publication":false}"#).is_ok());
        for body in [
            br#"{"schema":1,"translation":"none","publication":false}"#.as_slice(),
            br#"{"schema":1,"translation":"live","publication":true}"#,
            br#"{"schema":1,"translation":"batch","publication":true,"executor":"other"}"#,
            br#"{"schema":1,"translation":"single","publication":true,"collection_origin":"https://outside.test"}"#,
            br#"{"schema":2,"translation":"single","publication":true}"#,
        ] {
            assert!(parse(body).is_err());
        }
    }
}
