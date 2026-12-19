//! Explicit per-request glossary generation. Reuse the two-phase worker,
//! original prompt templates, SQLite queue and shared RPD admission.
#[path = "glossary/capture.rs"]
mod capture;
#[path = "glossary/execute.rs"]
mod execute;
#[path = "glossary/job.rs"]
mod job;
#[path = "glossary/provider.rs"]
mod provider;
#[path = "glossary/request_step.rs"]
mod request_step;

use fuul_application_core::desktop_key_review::snapshot_disposable;
use fuul_storage_core::Result;
use serde_json::{json, Value};
use std::{
    io::{self, BufRead, Read},
    path::Path,
};

fn input() -> Result<Value> {
    let mut line = Vec::new();
    io::stdin()
        .lock()
        .take(65537)
        .read_until(b'\n', &mut line)?;
    if line.len() > 65536 || line.pop() != Some(b'\n') {
        return Err("invalid glossary review line".into());
    }
    Ok(serde_json::from_slice(&line)?)
}

pub(crate) async fn run(mode: &str, root: &Path, scope: [i64; 3]) -> Result<Value> {
    capture::verify_root(root)?;
    match mode {
        "--disposable-glossary-options" => snapshot_disposable(root),
        "--disposable-glossary-draft" => {
            let plan = capture::Prepared::new(root, scope, serde_json::from_value(input()?)?)?;
            let state = job::inspect(root, &plan)?;
            Ok(json!({
                "status":"GLOSSARY_DRAFT","production_authority":false,
                "plan":plan.review(),"state":state,"remaining":plan.remaining(root)?
            }))
        }
        "--disposable-glossary-events" => {
            let approval = input()?;
            if approval["consent"] != "GENERATE_GLOSSARY_WITH_CONFIRMED_REQUESTS" {
                return Err("explicit glossary consent required".into());
            }
            execute::run(root, scope, &approval["plan"]).await
        }
        _ => Err("invalid glossary operation".into()),
    }
}
