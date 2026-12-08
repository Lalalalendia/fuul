//! Synthetic-clock differential adapter; no sockets or actual API keys.
use fuul_provider_core::{
    network::{Admission, Config, Controller, Outcome, Permit},
    network_registry::Registry,
    quota_window, Result,
};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    io::{self, BufRead},
};

fn text<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn f(v: &Value, k: &str, d: f64) -> f64 {
    v[k].as_f64().unwrap_or(d)
}
fn n(v: &Value, k: &str, d: usize) -> usize {
    v[k].as_u64().map(|n| n as usize).unwrap_or(d)
}
fn rows<'a>(v: &'a Value, k: &str) -> &'a [Value] {
    v[k].as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn config(v: &Value) -> Config {
    let mut c = Config::new(n(v, "max_inflight", 4), f(v, "start_interval_seconds", 0.2));
    c.circuit_threshold = n(v, "circuit_threshold", c.circuit_threshold);
    c.circuit_base_delay = f(v, "circuit_base_delay", c.circuit_base_delay);
    c.max_circuit_delay = f(v, "max_circuit_delay", c.max_circuit_delay);
    c.recovery_successes = n(v, "recovery_successes", c.recovery_successes);
    c.rolling_window = n(v, "rolling_window", c.rolling_window);
    c.health_min_samples = n(v, "health_min_samples", c.health_min_samples);
    c.degraded_error_ratio = f(v, "degraded_error_ratio", c.degraded_error_ratio);
    c.circuit_error_ratio = f(v, "circuit_error_ratio", c.circuit_error_ratio);
    c
}
fn outcome(v: &Value) -> Outcome {
    match text(v, "outcome") {
        "success" => Outcome::Success,
        "network_error" => Outcome::NetworkError,
        "provider_error" => Outcome::ProviderError,
        _ => Outcome::Neutral,
    }
}

fn acquire(c: &mut Controller, now: &mut f64, role: &str, blocked: bool) -> Result<Option<Permit>> {
    let ticket = c.enqueue(*now, role);
    for _ in 0..100_000 {
        match c.poll(*now, ticket)? {
            Admission::Granted(p) => return Ok(Some(p)),
            Admission::Wait(delay) => {
                *now += delay;
                if blocked {
                    c.cancel(ticket);
                    return Ok(None);
                }
            }
        }
    }
    c.cancel(ticket);
    Err("probe waited too long".into())
}

fn network(v: &Value) -> Result<Value> {
    let mut c = Controller::new(config(&v["config"]));
    let mut now = f(v, "now", 100.0);
    let mut permits: HashMap<String, Permit> = HashMap::new();
    let mut tickets: HashMap<String, u64> = HashMap::new();
    let mut output = Vec::new();
    for a in rows(v, "actions") {
        let name = text(a, "name");
        let role = a["role"].as_str().unwrap_or("translation");
        let result = match text(a, "op") {
            "advance" => {
                now += f(a, "seconds", 0.0);
                Value::Null
            }
            "limits" => {
                c.update_limits(
                    now,
                    n(a, "max_inflight", 4),
                    f(a, "start_interval_seconds", 0.2),
                );
                Value::Null
            }
            "enqueue" => {
                let t = c.enqueue(now, role);
                tickets.insert(name.to_owned(), t);
                json!(t)
            }
            "winner" => json!(c.winner(now)),
            "cancel" => {
                c.cancel(tickets[name]);
                Value::Null
            }
            "acquire" | "blocked" => {
                match acquire(&mut c, &mut now, role, text(a, "op") == "blocked")? {
                    Some(p) => {
                        let data = p.data().clone();
                        permits.insert(name.to_owned(), p);
                        data
                    }
                    None => json!({"cancelled":true}),
                }
            }
            "finish" => c.finish(
                now,
                permits.get(name),
                outcome(a),
                f(a, "retry_after", 0.0),
                |d| d * f(v, "jitter", 1.0),
            ),
            "snapshot" => c.snapshot(now),
            _ => return Err("unknown network operation".into()),
        };
        output.push(result);
    }
    Ok(json!({"output":output,"snapshot":c.snapshot(now),"now":now}))
}

fn registry(v: &Value) -> Result<Value> {
    let r = Registry::default();
    let mut now = f(v, "now", 100.0);
    let mut output = Vec::new();
    for a in rows(v, "actions") {
        let result = match text(a, "op") {
            "advance" => {
                now += f(a, "seconds", 0.0);
                Value::Null
            }
            "clear" => {
                r.clear()?;
                Value::Null
            }
            "snapshot" => r.snapshot(now)?,
            "get" => {
                let c = r.get(
                    text(a, "identity"),
                    now,
                    n(a, "max_inflight", 4),
                    f(a, "start_interval_seconds", 0.2),
                )?;
                let state = c.lock().map_err(|_| "network poisoned")?.snapshot(now);
                state
            }
            _ => return Err("unknown network registry operation".into()),
        };
        output.push(result);
    }
    Ok(json!({"output":output,"snapshot":r.snapshot(now)?}))
}
fn run(v: &Value) -> Result<Value> {
    match text(v, "op") {
        "network" => network(v),
        "registry" => registry(v),
        "quota" => {
            let now = f(v, "now", 100.0);
            let available = v["timezone_available"].as_bool().unwrap_or(true);
            let exhausted = v["exhausted_at"].as_f64();
            let level = v["level"].as_i64().unwrap_or(0);
            Ok(
                json!({"start":quota_window::window_start(&v["policy"],now,available),
                "active":quota_window::limit_active(&v["policy"],exhausted,level,now,available),
                "next":quota_window::next_reset(&v["policy"],exhausted,now,available)}),
            )
        }
        "budget" => Ok(quota_window::budget_spec(
            &v["providers"],
            &v["key_info"],
            text(v, "model"),
        )),
        _ => Err("unknown operation".into()),
    }
}
fn main() -> Result<()> {
    for line in io::stdin().lock().lines() {
        let v: Value = serde_json::from_str(&line?)?;
        let result = match run(&v) {
            Ok(data) => json!({"ok":true,"data":data}),
            Err(e) => json!({"ok":false,"error":e.to_string()}),
        };
        println!("{result}");
    }
    Ok(())
}
