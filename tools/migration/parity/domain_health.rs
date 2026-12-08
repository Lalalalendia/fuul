//! M04 laboratory candidate. Not production code and not full SOURCE-002.
use std::collections::HashMap;
use std::io::{self, BufRead};

#[derive(Default)]
struct State {
    failures: u32,
    successes: u32,
    blocked: bool,
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut threshold = 5;
    let mut states: HashMap<String, State> = HashMap::new();
    for line in io::stdin().lock().lines() {
        let line = line?;
        let (op, argument) = line.split_once('\t').ok_or("missing argument")?;
        if op == "new" {
            let value: i32 = argument.parse()?;
            threshold = if value == 0 { 5 } else { value.max(1) } as u32;
            states.clear();
            continue;
        }
        let lower = argument.trim().to_lowercase();
        let domain = lower.strip_prefix("www.").unwrap_or(&lower).to_string();
        let state = states.entry(domain).or_default();
        match op {
            "failure" => {
                state.failures += 1;
                if state.failures >= threshold {
                    state.blocked = true;
                }
            }
            "success" => {
                state.successes += 1;
                state.failures = 0;
                state.blocked = false;
            }
            "query" => (),
            _ => return Err(format!("invalid operation {op}").into()),
        }
        println!("{}\t{}\t{}", state.failures, state.successes, u8::from(state.blocked));
    }
    Ok(())
}
