//! Explicit operator-only public reader pilot. Prints a preview; never writes SQLite.
use fuul_application_core::browser_runtime::read_public_chapter;
use std::{env, path::PathBuf};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = env::args_os().skip(1);
    let worker = PathBuf::from(args.next().ok_or("missing worker executable")?);
    let url = args.next().ok_or("missing public chapter URL")?;
    let url = url.to_str().ok_or("invalid chapter URL")?;
    if args.next().as_deref() != Some(std::ffi::OsStr::new("--allow-public-read")) {
        return Err(
            "explicit --allow-public-read required; use only authorized public pages".into(),
        );
    }
    if args.next().is_some() {
        return Err("one chapter URL only".into());
    }
    let result = read_public_chapter(&worker, url, "")?;
    let available = result.text().is_some();
    println!(
        "{}",
        serde_json::to_string_pretty(&result.into_parser_value())?
    );
    if !available {
        return Err("chapter not confirmed; no text saved and no retry".into());
    }
    Ok(())
}
