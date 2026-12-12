//! Minimal native executable fixture, not the FUUL GUI.
use std::io;

fn main() {
    let mut args = std::env::args_os().skip(1);
    let mode = args.next();
    if cfg!(fixture_bad) {
        std::process::exit(3);
    }
    let version = if cfg!(fixture_v2) { "0.2.0" } else { "0.1.0" };
    match mode.as_deref().and_then(|mode| mode.to_str()) {
        Some("--fixture-health") => println!("FUUL fixture {version}"),
        Some("--fixture-session") => {
            let ready = args.next().expect("missing fixture marker");
            std::fs::write(ready, version).unwrap();
            let mut command = String::new();
            io::stdin().read_line(&mut command).unwrap();
            if command.trim() != "shutdown" {
                std::process::exit(4);
            }
        }
        _ => std::process::exit(2),
    }
}
