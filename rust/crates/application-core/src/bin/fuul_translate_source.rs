//! Explicit disposable profile translation executor. Replay is offline;
//! live mode requires separate, hash-bound operator admission.
use fuul_application_core::{
    database_translation::DatabaseChapterJob,
    desktop_job_wire::{acknowledge, emit},
};
use fuul_storage_core::{
    project_store::fixture_write::{ChapterIdentity, FixtureWriteSession},
    Result,
};
use serde_json::{json, Value};
use std::{
    ffi::OsString,
    fs,
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

#[path = "fuul_translate_source/live.rs"]
mod live;

fn id(arg: &OsString) -> Result<i64> {
    let value = arg.to_str().ok_or("invalid chapter identity")?.parse()?;
    if value <= 0 {
        return Err("invalid chapter identity".into());
    }
    Ok(value)
}

fn fixture(root: &Path) -> Result<Value> {
    let root = root.canonicalize()?;
    let path = root.join(".fuul-translation-replay.json");
    let meta = fs::symlink_metadata(&path)?;
    if !meta.is_file()
        || meta.file_type().is_symlink()
        || path.canonicalize()? != path
        || meta.len() > 1024 * 1024
    {
        return Err("invalid disposable replay file".into());
    }
    Ok(serde_json::from_slice(&fs::read(path)?)?)
}

fn proceed(stage: &str, done: usize) -> Result<bool> {
    Ok(acknowledge(stage, done, 1)?)
}

async fn translate(
    writer: &mut FixtureWriteSession,
    key: ChapterIdentity,
    mode: &Mode,
    now: f64,
    name: &str,
) -> Result<Value> {
    let job = DatabaseChapterJob::prepare(writer, key, name)?;
    job.save_checkpoint()?;
    let cancelled = json!({"status":"CANCELLED","cancelled":true,"chapter_index":key.chapter});
    if !proceed("translate", 0)? {
        return Ok(cancelled);
    }
    let result = match mode {
        Mode::Replay(replay) => job.replay_fixture(replay, now).await?,
        Mode::Live(plan) => plan.execute(&job, now).await?,
    };
    if result["status"] != "COMPLETED" {
        return Ok(json!({"status":"TRANSLATION_HELD","chapter_index":key.chapter}));
    }
    if !proceed("translate", 1)? || !proceed("commit", 1)? {
        return Ok(cancelled);
    }
    job.commit(writer, &result)
}

enum Mode {
    Replay(Value),
    Live(Box<live::Plan>),
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let reviewed = args.first().is_some_and(|arg| {
        arg == "--disposable-live-reviewed-translation-events"
    });
    let standard = args.len() == 6
        && (args[0] == "--disposable-translation-events"
            || args[0] == "--disposable-live-translation-events");
    if !standard && !(reviewed && args.len() == 7) {
        return Err(
            "expected explicit disposable translation ROOT ACCOUNT PROJECT SOURCE CHAPTER".into(),
        );
    }
    let root = Path::new(&args[1]);
    if !root.is_absolute() {
        return Err("absolute disposable profile required".into());
    }
    let key = ChapterIdentity {
        account: id(&args[2])?,
        project: id(&args[3])?,
        source: id(&args[4])?,
        chapter: id(&args[5])?,
    };
    let time = SystemTime::now();
    let elapsed = time.duration_since(UNIX_EPOCH)?;
    let timestamp = chrono::DateTime::<chrono::Utc>::from(time).to_rfc3339();
    let name = format!("qt-{}-{}", std::process::id(), elapsed.as_nanos());
    let mut writer = FixtureWriteSession::open(root, &timestamp)?;
    let mode = if reviewed || args[0] == "--disposable-live-translation-events" {
        let expected = if reviewed {
            Some(args[6].to_str().ok_or("invalid live review digest")?)
        } else {
            None
        };
        Mode::Live(Box::new(live::Plan::load(root, key, expected)?))
    } else {
        Mode::Replay(fixture(root)?)
    };
    let mut receipt = translate(&mut writer, key, &mode, elapsed.as_secs_f64(), &name).await?;
    drop(writer);
    receipt["event"] = json!("finished");
    receipt["job_kind"] = json!("translation");
    if matches!(mode, Mode::Live(_)) {
        receipt["provider_mode"] = json!("live");
    }
    receipt["worker_closed"] = json!(true);
    receipt["production_authority"] = json!(false);
    emit(&receipt)
}
