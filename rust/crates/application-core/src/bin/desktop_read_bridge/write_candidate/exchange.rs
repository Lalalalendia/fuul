//! File exchange has no remote requests; import uses explicit approved revision.
use fuul_storage_core::{
    project_store::{
        fixture_write::FixtureWriteSession,
        workspace_exchange::{self, Scope},
    },
    Result,
};
use std::{ffi::OsStr, path::Path};

fn text(value: &OsStr) -> Result<&str> {
    value
        .to_str()
        .ok_or_else(|| "invalid exchange argument".into())
}

fn ready(
    root: &Path,
    scope: Scope,
    path: &Path,
    now: &str,
    expected: &str,
    action: &str,
    consent: &str,
) -> Result<serde_json::Value> {
    Ok(match (action, consent) {
        ("ready-preview", approval @ ("READ_READY_SKIP" | "READ_READY_REPLACE")) => {
            workspace_exchange::ready::preview(root, scope, path, approval == "READ_READY_REPLACE")?
        }
        ("ready-import", approval @ ("IMPORT_READY_SKIP" | "IMPORT_READY_REPLACE")) => {
            let root = workspace_exchange::check_workspace(root)?;
            let mut writer = FixtureWriteSession::open(&root, now)?;
            writer.import_ready_workspace(
                scope,
                path,
                expected,
                approval == "IMPORT_READY_REPLACE",
            )?
        }
        _ => return Err("explicit ready import consent required".into()),
    })
}

pub(crate) fn run() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(2).collect();
    let [root, account, project, source, action, path, now, expected, consent] = args.as_slice()
    else {
        return Err("expected scoped exchange operation".into());
    };
    let root = Path::new(root);
    let path = Path::new(path);
    let scope = Scope {
        account: text(account)?.parse()?,
        project: text(project)?.parse()?,
        source: text(source)?.parse()?,
    };
    let now = text(now)?;
    chrono::NaiveDateTime::parse_from_str(now, "%Y-%m-%dT%H:%M:%S")?;
    let result = dispatch(
        root,
        scope,
        path,
        now,
        text(expected)?,
        text(action)?,
        text(consent)?,
    )?;
    println!("{}", serde_json::to_string(&result)?);
    Ok(())
}

fn dispatch(
    root: &Path,
    scope: Scope,
    path: &Path,
    now: &str,
    expected: &str,
    action: &str,
    consent: &str,
) -> Result<serde_json::Value> {
    Ok(match (action, consent) {
        ("preview", "READ_EXCHANGE") => workspace_exchange::preview(root, scope, path, now)?,
        ("rulate-book", "EXPORT_RULATE_BOOK") if scope.source == 0 => {
            let timestamp = chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now())
                .to_rfc3339_opts(chrono::SecondsFormat::Secs, true);
            workspace_exchange::book_rescue::export(root, scope, path, &timestamp)?
        }
        (action @ ("ready-preview" | "ready-import"), consent) => {
            ready(root, scope, path, now, expected, action, consent)?
        }
        (kind @ ("source" | "translation"), "EXPORT_EXCHANGE") => {
            workspace_exchange::export(root, scope, path, kind, now)?
        }
        ("import", approval @ ("IMPORT_SAME_SOURCE" | "IMPORT_OTHER_SOURCE")) => {
            let root = workspace_exchange::check_workspace(root)?;
            let mut writer = FixtureWriteSession::open(&root, now)?;
            writer.import_workspace_exchange(
                scope,
                path,
                now,
                expected,
                approval == "IMPORT_OTHER_SOURCE",
            )?
        }
        _ => return Err("explicit exchange consent required".into()),
    })
}
