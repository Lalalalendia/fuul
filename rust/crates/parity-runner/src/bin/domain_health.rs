//! Wire adapter only. The algorithm is imported from fuul-source-core.
use fuul_source_core::DomainOpenHealth;
use std::io::{self, BufRead};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut health = DomainOpenHealth::default();
    for line in io::stdin().lock().lines() {
        let line = line?;
        let (op, argument) = line.split_once('\t').ok_or("missing argument")?;
        if op == "new" {
            health = DomainOpenHealth::new(argument.parse()?);
            continue;
        }
        let state = match op {
            "failure" => health.record_open_failure(argument),
            "success" => health.record_success(argument),
            "query" => health.state(argument),
            _ => return Err(format!("invalid operation {op}").into()),
        };
        println!(
            "{}\t{}\t{}",
            state.consecutive_failures,
            state.successes,
            u8::from(state.blocked)
        );
    }
    Ok(())
}
