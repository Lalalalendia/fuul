//! Separate local updater process for the Qt presentation layer.
use fuul_application_core::updater::run_desktop_bridge;
use std::io;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args_os().skip(1);
    if args.next().as_deref() != Some(std::ffi::OsStr::new("--stdio")) || args.next().is_some() {
        return Err("usage: fuul_update_bridge --stdio".into());
    }
    run_desktop_bridge(io::stdin().lock(), io::stdout().lock())?;
    Ok(())
}
