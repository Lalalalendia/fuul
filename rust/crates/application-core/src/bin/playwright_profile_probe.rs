//! Exercise only disposable browser profiles with the real FUUL profile lease.
use fuul_application_core::browser_runtime::CandidateWorker;
use serde_json::json;
use std::{env, path::Path};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn read(client: &mut CandidateWorker, expected: &str) -> Result<()> {
    assert_eq!(
        client.fixture_command(json!({"op":"navigate","path":"/ready"}))?,
        json!({"status":200,"path":"/ready","outcome":"ready"})
    );
    assert_eq!(
        client.fixture_command(json!({"op":"fixture_session_read"}))?,
        json!({"local":expected,"cookie":expected})
    );
    Ok(())
}

fn session(
    worker: &Path,
    origin: &str,
    root: &Path,
    account: i64,
    before: &str,
    after: &str,
) -> Result<()> {
    let path = root.join(format!("acc_{account}_fixture"));
    let mut client = CandidateWorker::launch_fixture_profile(worker, origin, &path, account)?;
    assert!(path.join(".lock").is_file());
    assert!(CandidateWorker::launch_fixture_profile(worker, origin, &path, account).is_err());
    read(&mut client, before)?;
    assert_eq!(
        client.fixture_command(json!({"op":"fixture_session_update","value":after}))?,
        json!({"local":after,"cookie":after})
    );
    client.close()?;
    assert!(!path.join(".lock").exists());
    let mut reopened = CandidateWorker::launch_fixture_profile(worker, origin, &path, account)?;
    read(&mut reopened, after)?;
    reopened.close()?;
    assert!(!path.join(".lock").exists());
    println!(
        "PASS profile {account}: Python state, exclusive lock, Rust update, reopen, clean close"
    );
    Ok(())
}

fn main() -> Result<()> {
    let mut args = env::args_os().skip(1);
    let worker = args.next().ok_or("missing worker")?;
    let origin = args.next().ok_or("missing origin")?;
    let root = args.next().ok_or("missing fixture root")?;
    let mode = args.next().ok_or("missing mode")?;
    let worker = Path::new(&worker);
    let origin = origin.to_str().ok_or("invalid origin")?;
    let root = Path::new(&root);
    let a = root.join("acc_1001_fixture");
    if mode == "busy" {
        assert!(CandidateWorker::launch_fixture_profile(worker, origin, &a, 1001).is_err());
        assert!(a.join(".lock").is_file());
        println!("PASS refusal while Python owns the fixture");
        return Ok(());
    }
    if mode == "uncertain" {
        let client = CandidateWorker::launch_fixture_profile(worker, origin, &a, 1001)?;
        drop(client);
        assert!(a.join(".lock").is_file());
        assert!(CandidateWorker::launch_fixture_profile(worker, origin, &a, 1001).is_err());
        println!("PASS unconfirmed close retains lock");
        return Ok(());
    }
    assert_eq!(mode, "roundtrip");
    assert!(CandidateWorker::launch_fixture_profile(worker, origin, &a, 1002).is_err());
    assert!(!a.join(".lock").exists());
    session(worker, origin, root, 1001, "python-a", "rust-a")?;
    session(worker, origin, root, 1002, "python-b", "rust-b")?;
    Ok(())
}
