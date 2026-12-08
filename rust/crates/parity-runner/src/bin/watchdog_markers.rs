//! Wire adapter only. The algorithms are imported from fuul-source-core.
use fuul_source_core::{detect_browser_network_error, PageActivityWatchdog};
use std::io::{self, BufRead};

fn decode_hex(s: &str) -> Result<String, Box<dyn std::error::Error>> {
    if !s.is_ascii() || s.len() % 2 != 0 {
        return Err("invalid wire hex".into());
    }
    let bytes = (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16))
        .collect::<Result<Vec<_>, _>>()?;
    Ok(String::from_utf8(bytes)?)
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut watchdog = PageActivityWatchdog::new(10.0);
    for line in io::stdin().lock().lines() {
        let line = line?;
        let fields: Vec<&str> = line.split('\t').collect();
        match fields.as_slice() {
            ["new", timeout] => watchdog = PageActivityWatchdog::new(timeout.parse()?),
            ["observe", signature, now] => {
                let stalled = watchdog.observe(decode_hex(signature)?, now.parse()?);
                println!("watchdog:{}", u8::from(stalled));
            }
            ["marker", url, html] => {
                let result = detect_browser_network_error(&decode_hex(url)?, &decode_hex(html)?);
                println!("marker:{result}");
            }
            _ => return Err(format!("invalid wire record: {line}").into()),
        }
    }
    Ok(())
}
