//! Explicit local source collection executor; no production browser authority.
use fuul_application_core::browser_runtime::{
    collect_guarded_fixture_source, collect_guarded_fixture_source_controlled,
    FixtureCollectionRequest, SourceLayout,
};
use fuul_storage_core::project_store::fixture_write::FixtureWriteSession;
use std::{
    env,
    ffi::OsString,
    io::{self, BufRead, Read, Write},
    path::Path,
    time::SystemTime,
};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn string(arg: &OsString) -> Result<&str> {
    arg.to_str().ok_or("invalid collection argument".into())
}

fn emit(value: &serde_json::Value) -> Result<()> {
    let mut output = io::stdout().lock();
    writeln!(output, "{}", serde_json::to_string(value)?)?;
    output.flush()?;
    Ok(())
}

fn acknowledge(stage: &str, done: usize, total: usize) -> std::result::Result<bool, String> {
    emit(&serde_json::json!({"event":stage,"done":done,"total":total}))
        .map_err(|error| error.to_string())?;
    let mut bytes = Vec::new();
    io::stdin()
        .lock()
        .take(32)
        .read_until(b'\n', &mut bytes)
        .map_err(|error| error.to_string())?;
    match bytes.as_slice() {
        b"continue\n" | b"continue\r\n" => Ok(true),
        b"cancel\n" | b"cancel\r\n" | b"" => Ok(false),
        _ => Err("invalid collection owner acknowledgement".into()),
    }
}

fn validate_args(args: &[OsString]) -> Result<()> {
    if args.len() < 9
        || args.len() > 17
        || !(args[0] == "--disposable-collection" || args[0] == "--disposable-collection-events")
    {
        return Err("usage: fuul_collect_source --disposable-collection ROOT WORKER ORIGIN ACCOUNT PROJECT SOURCE LAYOUT INDEX...".into());
    }
    let root = Path::new(&args[1]);
    let binary = Path::new(&args[2]);
    if !root.is_absolute() || !binary.is_absolute() {
        return Err("absolute fixture root and browser worker required".into());
    }
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    validate_args(&args)?;
    let root = Path::new(&args[1]);
    let binary = Path::new(&args[2]);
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
    let events = args[0] == "--disposable-collection-events";
    let origin = string(&args[3])?;
    let mut receipt = if events {
        collect_guarded_fixture_source_controlled(
            &mut writer,
            binary,
            origin,
            request,
            acknowledge,
        )?
    } else {
        collect_guarded_fixture_source(&mut writer, binary, origin, request)?
    };
    // Release the database connection and its lease before the terminal
    // acknowledgement is observable by the GUI.
    drop(writer);
    receipt["worker_closed"] = serde_json::json!(true);
    receipt["production_authority"] = serde_json::json!(false);
    if events {
        receipt["event"] = serde_json::json!("finished");
    }
    emit(&receipt)
}
