//! M04 independent laboratory implementation; not production code.
use std::io::{self, BufRead};

const MARKERS: &[&str] = &[
    "chrome-error://chromewebdata",
    "err_name_not_resolved",
    "dns_probe_finished_nxdomain",
    "err_connection_timed_out",
    "err_connection_refused",
    "err_connection_reset",
    "err_address_unreachable",
    "err_internet_disconnected",
    "err_proxy_connection_failed",
    "err_network_changed",
    "err_tunnel_connection_failed",
];

fn decode_hex(s: &str) -> Result<String, Box<dyn std::error::Error>> {
    if !s.is_ascii() || s.len() % 2 != 0 {
        return Err("invalid wire hex".into());
    }
    let bytes = (0..s.len()).step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i+2], 16))
        .collect::<Result<Vec<_>, _>>()?;
    Ok(String::from_utf8(bytes)?)
}

fn marker(url: &str, html: &str) -> &'static str {
    let haystack = format!("{url}\n{html}").to_lowercase();
    MARKERS.iter().copied().find(|m| haystack.contains(m)).unwrap_or("")
}

struct Watchdog {
    timeout: f64,
    last: Option<(String, f64)>,
}

impl Watchdog {
    fn new(timeout: f64) -> Self {
        Self {
            timeout: if timeout == 0.0 { 10.0 } else { timeout.max(1.0) },
            last: None,
        }
    }

    fn observe(&mut self, signature: String, now: f64) -> bool {
        if let Some((old, changed_at)) = &self.last {
            if old == &signature {
                return now - changed_at >= self.timeout;
            }
        }
        self.last = Some((signature, now));
        false
    }
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut watchdog = Watchdog::new(10.0);
    for line in io::stdin().lock().lines() {
        let line = line?;
        let fields: Vec<&str> = line.split('\t').collect();
        match fields.as_slice() {
            ["new", timeout] => watchdog = Watchdog::new(timeout.parse()?),
            ["observe", signature, now] => {
                let stalled = watchdog.observe(decode_hex(signature)?, now.parse()?);
                println!("watchdog:{}", u8::from(stalled));
            }
            ["marker", url, html] => {
                let result = marker(&decode_hex(url)?, &decode_hex(html)?);
                println!("marker:{result}");
            }
            _ => return Err(format!("invalid wire record: {line}").into()),
        }
    }
    Ok(())
}
