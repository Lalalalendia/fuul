//! Bounded query-only preview for the future native confirmation dialog.
use fuul_storage_core::{
    project_store::publication_review::{preview, ReviewRequest},
    Result,
};
use serde::Deserialize;
use std::{
    env,
    io::{self, Read},
    path::PathBuf,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    selection: ReviewRequest,
    now: String,
    expected: Option<String>,
}

fn main() -> Result<()> {
    let mut args = env::args_os().skip(1);
    let db = PathBuf::from(args.next().ok_or("missing preview database")?);
    if args.next().is_some() || !db.is_absolute() || !db.is_file() {
        return Err("expected existing absolute database path".into());
    }
    let mut bytes = Vec::new();
    io::stdin().take(65537).read_to_end(&mut bytes)?;
    if bytes.len() > 65536 {
        return Err("oversized publication review request".into());
    }
    let input: Input = serde_json::from_slice(&bytes)?;
    let result = preview(&db, &input.selection, &input.now)?;
    if let Some(expected) = &input.expected {
        result.require(expected)?;
    }
    println!("{}", serde_json::to_string(&result)?);
    Ok(())
}
