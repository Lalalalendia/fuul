//! Separate local updater process for the Qt presentation layer.
use fuul_application_core::updater::{prepared_launch, run_desktop_bridge, Version};
use std::{io, path::Path};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    match args.as_slice() {
        [mode] if mode == "--stdio" => {
            run_desktop_bridge(io::stdin().lock(), io::stdout().lock())?;
        }
        [mode, profile] if mode == "--prepared-launch" => {
            let current = Version::parse(
                option_env!("FUUL_DESKTOP_BUILD_VERSION").unwrap_or(env!("CARGO_PKG_VERSION")),
            )?;
            let result = prepared_launch(Path::new(profile), current)?;
            println!("{}", serde_json::json!({"executable":result}));
        }
        _ => return Err("usage: fuul_update_bridge --stdio | --prepared-launch PROFILE".into()),
    }
    Ok(())
}
