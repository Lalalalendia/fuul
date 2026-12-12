//! Offline candidate verifier; no production installation or publication.
use fuul_application_core::updater::{verify_offline_release, Version};
use std::path::Path;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if args.len() != 6 || args[0] != "--offline-preview" {
        return Err("usage: fuul_update_verify --offline-preview RELEASE_DIR PUBLIC_KEY_RAW CURRENT_VERSION FLOOR_VERSION STAGE_PARENT".into());
    }
    let current = Version::parse(args[3].to_str().ok_or("invalid current version")?)?;
    let floor = Version::parse(args[4].to_str().ok_or("invalid floor version")?)?;
    let receipt = verify_offline_release(
        Path::new(&args[1]),
        Path::new(&args[2]),
        current,
        floor,
        Path::new(&args[5]),
    )?;
    println!("{}", serde_json::to_string(&receipt)?);
    Ok(())
}
