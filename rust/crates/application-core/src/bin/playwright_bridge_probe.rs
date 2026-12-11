//! Drive the real application-core client against the isolated browser worker.
use fuul_application_core::browser_runtime::CandidateWorker;
use serde_json::Value;
use std::{env, fs, path::PathBuf};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = env::args_os().skip(1);
    let worker = PathBuf::from(args.next().ok_or("missing worker executable")?);
    let origin = args.next().ok_or("missing fixture origin")?;
    let origin = origin.to_str().ok_or("invalid fixture origin")?;
    let cases = PathBuf::from(args.next().ok_or("missing fixture cases")?);
    let cases: Vec<[Value; 2]> = serde_json::from_slice(&fs::read(cases)?)?;
    assert!(!cases.is_empty());
    let count = cases.len();
    let mut client = CandidateWorker::launch(&worker, origin)?;
    for (index, [request, expected]) in cases.into_iter().enumerate() {
        let observed = client.fixture_command(request)?;
        assert_eq!(observed, expected, "fixture case {}", index + 1);
    }
    client.close()?;
    println!("PASS application-core client, {count} command responses, confirmed shutdown");
    Ok(())
}
