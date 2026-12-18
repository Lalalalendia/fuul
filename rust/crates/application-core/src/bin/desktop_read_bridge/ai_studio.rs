//! Explicitly selected chapter batch, visible Chrome, durable candidates only.
#[path = "ai_studio/candidate.rs"]
mod candidate;

use fuul_application_core::ai_studio_web;
use fuul_storage_core::{
    project_store::fixture_write::TranslationSource, workspace_profile, Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    io::{self, BufRead, Read},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    thread,
    time::Duration,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    consent: String,
    account: i64,
    project: i64,
    source: i64,
    chapters: Vec<i64>,
    profile: String,
    model: String,
    system_instruction: String,
    timeout: u64,
    #[serde(default)]
    save_to_db: bool,
}

fn request() -> Result<Request> {
    let mut bytes = Vec::new();
    io::stdin()
        .lock()
        .take(262_145)
        .read_until(b'\n', &mut bytes)?;
    if bytes.len() > 262_144 || bytes.pop() != Some(b'\n') {
        return Err("missing or oversized AI Studio request".into());
    }
    let req: Request = serde_json::from_slice(&bytes)?;
    validate(&req)?;
    Ok(req)
}

fn validate(req: &Request) -> Result<()> {
    let unique: BTreeSet<_> = req.chapters.iter().copied().collect();
    if req.consent != "SEND_SELECTED_CHAPTERS_TO_AI_STUDIO"
        || [req.account, req.project, req.source]
            .iter()
            .any(|&id| id <= 0)
        || unique.is_empty()
        || unique.len() > 32
        || unique.len() != req.chapters.len()
        || unique.iter().any(|&id| id <= 0)
        || !(60..=1800).contains(&req.timeout)
        || req.system_instruction.trim().is_empty()
    {
        return Err("explicit scoped AI Studio request required".into());
    }
    Ok(())
}

fn arguments() -> Result<(PathBuf, PathBuf)> {
    let mut args = std::env::args_os().skip(2);
    let root = PathBuf::from(args.next().ok_or("missing workspace")?);
    let driver = PathBuf::from(args.next().ok_or("missing ChromeDriver")?);
    if args.next().is_some() || !root.is_absolute() || !driver.is_absolute() {
        return Err("absolute workspace and ChromeDriver required".into());
    }
    let root = root.canonicalize()?;
    if !workspace_profile::is_live(&root)? {
        return Err("existing live FUUL workspace required".into());
    }
    Ok((root, driver))
}

fn cancellation() -> Arc<AtomicBool> {
    let stop = Arc::new(AtomicBool::new(false));
    let signal = Arc::clone(&stop);
    thread::spawn(move || {
        let _ = io::stdin().read(&mut [0u8; 1]);
        signal.store(true, Ordering::Release);
    });
    stop
}

fn process_chapters(
    browser: &mut fuul_application_core::browser_runtime::BrowserSession,
    root: &Path,
    directory: &Path,
    req: &Request,
    chapters: &[TranslationSource],
    stop: &dyn Fn() -> bool,
    receipts: &mut Vec<Value>,
) -> Result<()> {
    for chapter in chapters {
        let path = candidate::chapter_path(directory, chapter);
        let prompt = if chapter.text().trim_start().starts_with(chapter.title()) {
            chapter.text().to_owned()
        } else {
            format!("{}\n\n{}", chapter.title(), chapter.text())
        };
        let page = browser.page()?;
        ai_studio_web::prepare(page, &req.model, &req.system_instruction, stop)?;
        let text = ai_studio_web::send_once(
            page,
            &req.model,
            &prompt,
            Duration::from_secs(req.timeout),
            stop,
            || {
                if !candidate::unchanged(root, chapter) {
                    return Err("source or target changed before AI Studio submission".into());
                }
                candidate::intent(&path, chapter, &req.model).map_err(|e| e.to_string())
            },
        )?;
        let receipt = candidate::response(&path, root, chapter, &req.model, &text)?;
        let unchanged = receipt["state"] == "REVIEW_REQUIRED";
        receipts.push(receipt);
        eprintln!("AI_STUDIO_PROGRESS {}/{}", receipts.len(), chapters.len());
        if !unchanged {
            return Err("source changed during AI Studio translation".into());
        }
        if req.save_to_db {
            candidate::save(&path, root, chapter, &req.model, &text)?;
            if let Some(receipt) = receipts.last_mut() {
                receipt["state"] = json!("DATABASE_SAVED");
                receipt["database_saved"] = json!(true);
            }
        }
    }
    Ok(())
}

fn execute(root: &Path, driver: &Path, req: &Request, stop: &dyn Fn() -> bool) -> Result<Value> {
    let chapters = candidate::review(root, [req.account, req.project, req.source], &req.chapters)?;
    let directory = candidate::directory(root)?;
    for chapter in &chapters {
        if candidate::chapter_path(&directory, chapter).exists() {
            return Err("retained chapter attempt exists; review before resending".into());
        }
    }
    if stop() {
        return Err("AI Studio stopped".into());
    }
    let mut browser = ai_studio_web::launch(root, driver, &req.profile)?;
    let mut receipts = Vec::new();
    let result = process_chapters(
        &mut browser,
        root,
        &directory,
        req,
        &chapters,
        stop,
        &mut receipts,
    );
    let closed = browser.close().is_ok();
    let error = result.err().map(|error| error.to_string());
    let saved = receipts
        .iter()
        .filter(|row| row["database_saved"] == true)
        .count();
    Ok(
        json!({"mode":"AI_STUDIO_WEB","status":if error.is_none() && closed {if req.save_to_db {"DATABASE_SAVED"} else {"CANDIDATES_READY"}} else {"REVIEW_REQUIRED"},
        "completed":receipts.len(),"total":chapters.len(),"candidates":receipts,
        "error":error,"browser_closed":closed,"automatic_retry":false,"saved":saved,"database_saved":saved>0}),
    )
}

pub(crate) fn run() -> Result<()> {
    let (root, driver) = arguments()?;
    let req = request()?;
    let stop = cancellation();
    let result = execute(&root, &driver, &req, &|| stop.load(Ordering::Acquire))?;
    println!("{}", serde_json::to_string(&result)?);
    Ok(())
}
