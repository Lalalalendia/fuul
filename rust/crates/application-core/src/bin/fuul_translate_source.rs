//! Explicit disposable profile translation executor. Replay is offline;
//! live mode requires separate, hash-bound operator admission.
use fuul_application_core::{
    database_translation::DatabaseChapterJob,
    desktop_job_wire::{acknowledge, emit},
    desktop_live_translation as live,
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
    mode: &mut Mode,
    now: f64,
    name: &str,
) -> Result<Value> {
    let job = DatabaseChapterJob::prepare(writer, key, name)?;
    job.save_checkpoint()?;
    if let Mode::Live(plan) = &mut *mode {
        plan.prepare_glossary(&job)?;
    }
    let cancelled = json!({"status":"CANCELLED","cancelled":true,"chapter_index":key.chapter});
    if !proceed("translate", 0)? {
        return Ok(cancelled);
    }
    let result = match &*mode {
        Mode::Replay(replay) => job.replay_fixture(replay, now).await?,
        Mode::Live(plan) => plan.execute(&job, now).await?,
    };
    if result["status"] != "COMPLETED" {
        return Ok(json!({"status":"TRANSLATION_HELD","chapter_index":key.chapter}));
    }
    if !proceed("translate", 1)? || !proceed("commit", 1)? {
        return Ok(cancelled);
    }
    if let Mode::Live(plan) = &*mode {
        plan.verify_glossary()?;
    }
    job.commit(writer, &result)
}

enum Mode {
    Replay(Value),
    Live(Box<live::Plan>),
}

struct Arguments<'a> {
    root: &'a Path,
    key: ChapterIdentity,
    mode: &'a str,
    review: Option<&'a str>,
    draft: Option<&'a str>,
}

fn parse_args(args: &[OsString]) -> Result<Arguments<'_>> {
    let mode = args
        .first()
        .and_then(|arg| arg.to_str())
        .ok_or("missing translation mode")?;
    let (review, draft) = match (mode, args.len()) {
        ("--disposable-translation-events" | "--disposable-live-translation-events", 6) => {
            (None, None)
        }
        ("--disposable-live-reviewed-translation-events" | "--disposable-live-key-review", 7) => (
            Some(args[6].to_str().ok_or("invalid live review digest")?),
            None,
        ),
        ("--disposable-live-draft-translation-events", 8) => (
            Some(args[6].to_str().ok_or("invalid live review digest")?),
            Some(args[7].to_str().ok_or("invalid live draft digest")?),
        ),
        _ => return Err("invalid explicit disposable translation arguments".into()),
    };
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
    Ok(Arguments {
        root,
        key,
        mode,
        review,
        draft,
    })
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let args = parse_args(&args)?;
    let root = args.root;
    let key = args.key;
    if args.mode == "--disposable-live-key-review" {
        return emit(&live::key_review(root, key, args.review)?);
    }
    let time = SystemTime::now();
    let elapsed = time.duration_since(UNIX_EPOCH)?;
    let timestamp = chrono::DateTime::<chrono::Utc>::from(time).to_rfc3339();
    let name = format!("qt-{}-{}", std::process::id(), elapsed.as_nanos());
    if fuul_storage_core::workspace_profile::is_live(&root.canonicalize()?)? {
        return Err("legacy single-chapter pilot cannot target a live profile".into());
    }
    let mut writer = FixtureWriteSession::open(root, &timestamp)?;
    let mut mode = if args.mode == "--disposable-translation-events" {
        Mode::Replay(fixture(root)?)
    } else {
        Mode::Live(Box::new(live::Plan::load(
            root,
            key,
            args.review,
            args.draft,
        )?))
    };
    let mut receipt = translate(&mut writer, key, &mut mode, elapsed.as_secs_f64(), &name).await?;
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
