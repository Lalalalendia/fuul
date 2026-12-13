//! Explicit local source collection executor; no production browser authority.
use fuul_application_core::browser_runtime::{
    collect_guarded_fixture_source, FixtureCollectionRequest, SourceLayout,
};
use fuul_storage_core::project_store::fixture_write::FixtureWriteSession;
use std::{env, ffi::OsString, path::Path, time::SystemTime};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn string(arg: &OsString) -> Result<&str> {
    arg.to_str().ok_or("invalid collection argument".into())
}

fn main() -> Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if args.len() < 9 || args.len() > 17 || args[0] != "--disposable-collection" {
        return Err("usage: fuul_collect_source --disposable-collection ROOT WORKER ORIGIN ACCOUNT PROJECT SOURCE LAYOUT INDEX...".into());
    }
    let root = Path::new(&args[1]);
    let binary = Path::new(&args[2]);
    if !root.is_absolute() || !binary.is_absolute() {
        return Err("absolute fixture root and browser worker required".into());
    }
    let layout = SourceLayout::from_name(string(&args[7])?).ok_or("unknown fixture layout")?;
    let chapters = args[8..]
        .iter()
        .map(|arg| Ok(string(arg)?.parse::<u32>()?))
        .collect::<Result<Vec<_>>>()?;
    let request = FixtureCollectionRequest {
        account: string(&args[4])?.parse()?,
        project: string(&args[5])?.parse()?,
        source: string(&args[6])?.parse()?,
        layout,
        chapters: &chapters,
    };
    let time = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(root, &time)?;
    let mut receipt =
        collect_guarded_fixture_source(&mut writer, binary, string(&args[3])?, request)?;
    receipt["worker_closed"] = serde_json::json!(true);
    receipt["production_authority"] = serde_json::json!(false);
    println!("{}", serde_json::to_string(&receipt)?);
    Ok(())
}
