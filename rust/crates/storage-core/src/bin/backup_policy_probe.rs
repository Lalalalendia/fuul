//! Test-only JSON lines adapter for the pure backup decisions.
use fuul_storage_core::{backup_policy::evaluate, Result};
use std::io::{self, BufRead};
fn main() -> Result<()> {
    for line in io::stdin().lock().lines() {
        let input = serde_json::from_str(&line?)?;
        let output = evaluate(&input)?;
        println!("{}", serde_json::to_string(&output)?);
    }
    Ok(())
}
