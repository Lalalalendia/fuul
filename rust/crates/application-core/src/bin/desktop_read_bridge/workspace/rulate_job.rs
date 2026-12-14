//! Shared bounded wire decoding and monotonic pacing for Rulate jobs.
use fuul_application_core::rulate_publishing::PublishClock;
use fuul_storage_core::Result;
use std::{
    ffi::OsStr,
    io::{self, BufRead, Read},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    thread,
    time::{Duration, Instant},
};

pub(super) struct Clock {
    start: Instant,
    stop: Arc<AtomicBool>,
}

impl Clock {
    pub(super) fn new(stop: Arc<AtomicBool>) -> Self {
        Self {
            start: Instant::now(),
            stop,
        }
    }
}

impl PublishClock for Clock {
    fn now(&self) -> f64 {
        self.start.elapsed().as_secs_f64()
    }

    fn stopped(&self) -> bool {
        self.stop.load(Ordering::Acquire)
    }

    fn wait(&mut self, seconds: f64) -> bool {
        let start = Instant::now();
        let limit = Duration::from_secs_f64(seconds);
        while !self.stopped() && start.elapsed() < limit {
            thread::sleep(Duration::from_millis(100).min(limit.saturating_sub(start.elapsed())));
        }
        !self.stopped()
    }
}

pub(super) fn request<T: serde::de::DeserializeOwned>() -> Result<T> {
    let mut bytes = Vec::new();
    io::stdin()
        .lock()
        .take(65537)
        .read_until(b'\n', &mut bytes)?;
    if bytes.len() > 65536 || bytes.pop() != Some(b'\n') {
        return Err("missing or oversized Rulate request".into());
    }
    Ok(serde_json::from_slice(&bytes)?)
}

pub(super) fn identity(value: &OsStr) -> Result<i64> {
    let value: i64 = value.to_str().ok_or("invalid identity")?.parse()?;
    if value <= 0 {
        return Err("invalid identity".into());
    }
    Ok(value)
}

pub(super) fn local_time(value: &str) -> Result<chrono::NaiveDateTime> {
    Ok(chrono::NaiveDateTime::parse_from_str(
        value,
        "%Y-%m-%dT%H:%M:%S",
    )?)
}
