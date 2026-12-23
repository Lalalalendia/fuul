//! Explicit disposable translation batch: recorded responses or reviewed live admission.
use fuul_application_core::desktop_job_wire::emit;
use fuul_storage_core::Result;
use serde_json::Value;
use std::path::{Path, PathBuf};

#[path = "fuul_translate_batch/alice_selection.rs"]
mod alice_selection;
#[path = "fuul_translate_batch/journal.rs"]
mod journal;
#[path = "fuul_translate_batch/live_batch.rs"]
mod live_batch;
#[path = "fuul_translate_batch/offline.rs"]
mod offline;
#[path = "fuul_translate_batch/parallel.rs"]
mod parallel;
#[path = "fuul_translate_batch/review.rs"]
mod review;

struct Args {
    mode: String,
    root: PathBuf,
    scope: [i64; 3],
    review: Option<String>,
}

fn arguments() -> Result<Args> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if !matches!(args.len(), 5 | 6) {
        return Err("expected explicit batch ROOT ACCOUNT PROJECT SOURCE [REVIEW_SHA256]".into());
    }
    let root = Path::new(&args[1]);
    if !root.is_absolute() {
        return Err("absolute disposable profile required".into());
    }
    let root = root.canonicalize()?;
    let mut scope = [0; 3];
    for (target, raw) in scope.iter_mut().zip(&args[2..5]) {
        *target = raw.to_str().ok_or("invalid batch identity")?.parse()?;
        if *target <= 0 {
            return Err("invalid batch identity".into());
        }
    }
    let mode = args[0].to_str().ok_or("invalid batch mode")?.to_owned();
    let requires_review = matches!(
        mode.as_str(),
        "--disposable-live-batch-events"
            | "--disposable-live-batch-recover"
            | "--disposable-live-batch-repair-review"
            | "--disposable-live-batch-repair-replay"
            | "--disposable-live-batch-repair-events"
            | "--disposable-live-batch-repair-import"
            | "--disposable-live-batch-retire"
    );
    let offline_review = matches!(
        mode.as_str(),
        "--disposable-batch-replay" | "--disposable-batch-resume"
    );
    let review = match (requires_review || offline_review, args.get(5)) {
        (true, Some(value)) => Some(
            value
                .to_str()
                .ok_or("invalid batch review digest")?
                .to_owned(),
        ),
        (_, None) if !requires_review => None,
        _ => return Err("invalid batch review digest argument".into()),
    };
    Ok(Args {
        mode,
        root,
        scope,
        review,
    })
}

async fn live_receipt(args: &Args) -> Result<Value> {
    let root = &args.root;
    let scope = args.scope;
    let digest = args.review.as_deref().ok_or("missing review")?;
    match args.mode.as_str() {
        "--disposable-live-batch-events" => live_batch::run(root, scope, digest).await,
        "--disposable-live-batch-recover" => live_batch::recover(root, scope, digest),
        "--disposable-live-batch-repair-review" => live_batch::repair_review(root, scope, digest),
        "--disposable-live-batch-repair-replay" => live_batch::repair_replay(root, scope, digest),
        "--disposable-live-batch-repair-events" => {
            live_batch::repair_events(root, scope, digest).await
        }
        "--disposable-live-batch-repair-import" => live_batch::repair_import(root, scope, digest),
        "--disposable-live-batch-retire" => live_batch::retire(root, scope, digest),
        _ => Err("invalid live batch mode".into()),
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args = arguments()?;
    let receipt = match args.mode.as_str() {
        "--alice-selection" => alice_selection::run(&args.root, args.scope).await?,
        "--disposable-glossary-options"
        | "--disposable-glossary-draft"
        | "--disposable-glossary-events" => {
            review::glossary(&args.mode, &args.root, args.scope).await?
        }
        "--disposable-batch-key-snapshot" => review::snapshot(&args.root, args.scope)?,
        "--disposable-batch-key-review" => review::plan(&args.root, args.scope)?,
        "--disposable-batch-draft-review" => review::draft_receipt(&args.root, args.scope)?,
        "--disposable-batch-replay" => {
            offline::run(&args.root, args.scope, false, args.review.as_deref()).await?
        }
        "--disposable-batch-resume" => {
            offline::run(&args.root, args.scope, true, args.review.as_deref()).await?
        }
        _ => live_receipt(&args).await?,
    };
    emit(&receipt)
}
