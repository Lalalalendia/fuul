//! JSONL oracle adapter with a synthetic clock and synthetic keys.
use fuul_provider_core::{
    key_pool::KeyPool,
    scheduler::{Admission, Limits, Permit, Scheduler},
    scheduler_registry::Registry,
    Result,
};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    io::{self, BufRead},
};

fn text<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn rows<'a>(v: &'a Value, k: &str) -> &'a [Value] {
    v[k].as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn strings(v: &Value, k: &str) -> Vec<String> {
    rows(v, k)
        .iter()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect()
}
fn n(v: &Value, k: &str) -> i64 {
    v[k].as_i64().unwrap_or(0)
}
fn f(v: &Value, k: &str) -> f64 {
    v[k].as_f64().unwrap_or(0.0)
}
fn limits(v: &Value) -> Limits {
    Limits::new(n(v, "rpm"), n(v, "tpm"), f(v, "rps"))
}

fn key_pool(v: &Value) -> Result<Value> {
    let pool = KeyPool::new(strings(v, "keys"))?;
    let mut output = Vec::new();
    for a in rows(v, "actions") {
        let key = text(a, "key");
        let value = match text(a, "op") {
            "next" => json!(pool.next_key()?),
            "add" => json!(pool.add_keys(&strings(a, "keys"))?),
            "active" => {
                pool.sync_active(&strings(a, "keys"))?;
                Value::Null
            }
            "map" => {
                pool.update_map(a["map"].clone())?;
                Value::Null
            }
            "get_map" => pool.map()?,
            "check" => json!(pool.check(key)?),
            "usable" => json!(pool.usable_keys()?),
            "pause" => {
                pool.pause(key)?;
                Value::Null
            }
            "resume" => {
                pool.resume(key)?;
                Value::Null
            }
            "exhaust" => {
                pool.exhaust(key)?;
                Value::Null
            }
            "release" => {
                pool.release(key)?;
                Value::Null
            }
            "idle" => json!(pool.has_idle()?),
            "non_exhausted" => json!(pool.has_non_exhausted()?),
            "counts" => pool.counts()?,
            _ => return Err("unknown key operation".into()),
        };
        output.push(value);
    }
    Ok(json!({"output":output,"counts":pool.counts()?}))
}

fn acquire(s: &mut Scheduler, now: &mut f64, a: &Value) -> Result<Permit> {
    let role = a["role"].as_str().unwrap_or("translation");
    let ticket = s.enqueue(*now, role, n(a, "tokens"))?;
    loop {
        match s.poll(*now, ticket)? {
            Admission::Granted(p) => return Ok(p),
            Admission::Wait(delay) => *now += delay,
        }
    }
}

fn scheduler(v: &Value) -> Result<Value> {
    let mut s = Scheduler::new(limits(v), v["aging"].as_f64());
    let mut now = f(v, "now");
    let mut permits: HashMap<String, Permit> = HashMap::new();
    let mut tickets: HashMap<String, u64> = HashMap::new();
    let mut output = Vec::new();
    for a in rows(v, "actions") {
        let name = text(a, "name");
        let value = match text(a, "op") {
            "advance" => {
                now += f(a, "seconds");
                Value::Null
            }
            "acquire" => match acquire(&mut s, &mut now, a) {
                Ok(p) => {
                    let data = p.data().clone();
                    permits.insert(name.to_owned(), p);
                    data
                }
                Err(e) => json!({"error":e.to_string()}),
            },
            "cancelled" => match s.enqueue(now, text(a, "role"), n(a, "tokens")) {
                Ok(t) => {
                    s.cancel(t);
                    json!({"cancelled":true})
                }
                Err(e) => json!({"error":e.to_string()}),
            },
            "enqueue" => {
                let t = s.enqueue(now, text(a, "role"), n(a, "tokens"))?;
                tickets.insert(name.to_owned(), t);
                json!(t)
            }
            "winner" => json!(s.winner(now)),
            "cancel" => {
                s.cancel(tickets[name]);
                Value::Null
            }
            "refund" => json!(permits.get(name).is_some_and(|p| s.refund(p))),
            "cooldown" => json!(s.cooldown(now, f(a, "seconds"))),
            "reset" => {
                s.reset();
                Value::Null
            }
            "decrease" => {
                s.decrease_rpm(f(a, "percentage"));
                Value::Null
            }
            "rpm" => {
                s.set_rpm(n(a, "value"));
                Value::Null
            }
            "tpm" => {
                s.set_tpm(n(a, "value"));
                Value::Null
            }
            "rps" => {
                s.set_rps(f(a, "value"));
                Value::Null
            }
            "delay" => {
                s.delay_next(now, f(a, "seconds"));
                Value::Null
            }
            "sync" => {
                s.sync_time(f(a, "value"));
                Value::Null
            }
            "proceed" => json!(s.can_proceed(now)),
            "snapshot" => s.snapshot(now),
            _ => return Err("unknown scheduler operation".into()),
        };
        output.push(value);
    }
    Ok(json!({"output":output,"snapshot":s.snapshot(now)}))
}

fn registry(v: &Value) -> Result<Value> {
    let r = Registry::default();
    let mut now = f(v, "now");
    let mut out = Vec::new();
    for a in rows(v, "actions") {
        match text(a, "op") {
            "advance" => {
                now += f(a, "seconds");
                out.push(Value::Null)
            }
            "clear" => {
                r.clear()?;
                out.push(Value::Null)
            }
            "snapshot" => out.push(r.snapshot(now)?),
            op => {
                let bucket = r.get(
                    text(a, "provider"),
                    text(a, "key"),
                    text(a, "model"),
                    limits(a),
                )?;
                let mut s = bucket.lock().map_err(|_| "bucket lock poisoned")?;
                let result = match op {
                    "get" => s.snapshot(now),
                    "decrease" => {
                        s.decrease_rpm(f(a, "percentage"));
                        Value::Null
                    }
                    "acquire" => acquire(&mut s, &mut now, a)?.data().clone(),
                    _ => return Err("unknown registry operation".into()),
                };
                out.push(result);
            }
        }
    }
    Ok(json!({"output":out,"snapshot":r.snapshot(now)?}))
}

fn run(v: &Value) -> Result<Value> {
    match text(v, "op") {
        "pool" => key_pool(v),
        "scheduler" => scheduler(v),
        "registry" => registry(v),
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
