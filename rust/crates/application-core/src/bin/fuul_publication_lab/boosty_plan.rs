//! Local queue planning only. No browser, credentials or remote receipts.
use super::cli::{read_request, Args};
use fuul_storage_core::{
    project_store::{boosty::workspace_plan, fixture_write::FixtureWriteSession},
    Result,
};
use serde::Deserialize;
use serde_json::Value;
use std::{fs, time::SystemTime};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PlanRequest {
    selection: workspace_plan::WorkspacePlan,
    now: String,
    expected: Option<String>,
    consent: Option<String>,
}

fn workspace_database(args: &Args) -> Result<std::path::PathBuf> {
    let marker = args.root.join(".fuul-workspace-ready");
    if !fs::symlink_metadata(&marker)?.is_file()
        || marker.canonicalize()? != marker
        || fs::metadata(&marker)?.len() != 24
        || fs::read(&marker)? != b"FUUL local workspace v1\n"
    {
        return Err("ordinary workspace required".into());
    }
    let db = args.root.join("projects.sqlite3");
    if !fs::symlink_metadata(&db)?.is_file() || db.canonicalize()? != db {
        return Err("invalid Boosty workspace database".into());
    }
    Ok(db)
}

pub(super) fn run(args: &Args) -> Result<Value> {
    let db = workspace_database(args)?;
    if args.mode == "--boosty-plan-options" {
        return workspace_plan::options(&db, args.owner, args.project);
    }
    let input: PlanRequest = read_request()?;
    match args.mode.as_str() {
        "--boosty-plan-review" if input.expected.is_none() && input.consent.is_none() => {
            workspace_plan::preview(&db, args.owner, args.project, &input.selection, &input.now)
        }
        "--boosty-plan-save"
            if input.consent.as_deref() == Some("SAVE_LOCAL_BOOSTY_QUEUE_ONLY") =>
        {
            let expected = input.expected.as_deref().ok_or("missing approved plan")?;
            let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
            let mut writer = FixtureWriteSession::open(&args.root, &timestamp)?;
            writer.save_boosty_workspace_plan(
                args.owner,
                args.project,
                &input.selection,
                &input.now,
                expected,
            )
        }
        _ => Err("invalid Boosty planning operation".into()),
    }
}
