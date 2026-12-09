//! Cancellation-safe ownership of queued tickets and admitted permits.
use crate::types::{Error, Request, Result};
use fuul_provider_core::{
    network::{self, Outcome},
    network_registry::Shared,
    scheduler,
    scheduler_registry::Bucket,
};
use serde_json::Value;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub(crate) struct SchedulerGrant {
    bucket: Bucket,
    clock: Instant,
    ticket: Option<u64>,
    permit: Option<scheduler::Permit>,
}

impl SchedulerGrant {
    pub(crate) async fn acquire(
        bucket: Bucket,
        clock: Instant,
        input: Request<'_>,
        tokens: i64,
    ) -> Result<Self> {
        input.allowed()?;
        let ticket = bucket
            .lock()
            .map_err(|_| Error::Admission)?
            .enqueue(clock.elapsed().as_secs_f64(), input.role, tokens)
            .map_err(|_| Error::Admission)?;
        let mut guard = Self {
            bucket,
            clock,
            ticket: Some(ticket),
            permit: None,
        };
        loop {
            input.allowed()?;
            let decision = guard
                .bucket
                .lock()
                .map_err(|_| Error::Admission)?
                .poll(clock.elapsed().as_secs_f64(), ticket)
                .map_err(|_| Error::Admission)?;
            match decision {
                scheduler::Admission::Granted(permit) => {
                    guard.ticket = None;
                    guard.permit = Some(permit);
                    return Ok(guard);
                }
                scheduler::Admission::Wait(delay) => wait(delay).await,
            }
        }
    }

    /// The RPD transaction committed; never refund RPM/TPM afterwards.
    pub(crate) fn started(&mut self) {
        self.permit = None;
    }

    pub(crate) fn backoff(&mut self, outcome: &Value) -> Result<()> {
        if outcome["kind"] == "TEMPORARY_LIMIT" {
            let now = self.clock.elapsed().as_secs_f64();
            let mut scheduler = self.bucket.lock().map_err(|_| Error::Admission)?;
            scheduler.cooldown(now, outcome["delay_seconds"].as_f64().unwrap_or(60.0));
            if scheduler.snapshot(now)["rpm_limit"].as_i64().unwrap_or(0) > 1 {
                scheduler.decrease_rpm(25.0);
            }
        }
        Ok(())
    }
}

impl Drop for SchedulerGrant {
    fn drop(&mut self) {
        if let Ok(mut scheduler) = self.bucket.lock() {
            if let Some(ticket) = self.ticket.take() {
                scheduler.cancel(ticket);
            }
            if let Some(permit) = self.permit.take() {
                scheduler.refund(&permit);
            }
        }
    }
}

pub(crate) struct NetworkGrant {
    controller: Shared,
    clock: Instant,
    ticket: Option<u64>,
    permit: Option<network::Permit>,
}

impl NetworkGrant {
    pub(crate) async fn acquire(
        controller: Shared,
        clock: Instant,
        input: Request<'_>,
    ) -> Result<Self> {
        input.allowed()?;
        let ticket = controller
            .lock()
            .map_err(|_| Error::Admission)?
            .enqueue(clock.elapsed().as_secs_f64(), input.role);
        let mut guard = Self {
            controller,
            clock,
            ticket: Some(ticket),
            permit: None,
        };
        loop {
            input.allowed()?;
            let decision = guard
                .controller
                .lock()
                .map_err(|_| Error::Admission)?
                .poll(clock.elapsed().as_secs_f64(), ticket)
                .map_err(|_| Error::Admission)?;
            match decision {
                network::Admission::Granted(permit) => {
                    guard.ticket = None;
                    guard.permit = Some(permit);
                    return Ok(guard);
                }
                network::Admission::Wait(delay) => wait(delay).await,
            }
        }
    }

    pub(crate) fn finish(&mut self, outcome: Outcome, delay: f64) -> Result<()> {
        let mut controller = self.controller.lock().map_err(|_| Error::Admission)?;
        controller.finish(
            self.clock.elapsed().as_secs_f64(),
            self.permit.take().as_ref(),
            outcome,
            delay,
            jitter,
        );
        Ok(())
    }
}

impl Drop for NetworkGrant {
    fn drop(&mut self) {
        if let Ok(mut controller) = self.controller.lock() {
            if let Some(ticket) = self.ticket.take() {
                controller.cancel(ticket);
            }
            if let Some(permit) = self.permit.take() {
                controller.finish(
                    self.clock.elapsed().as_secs_f64(),
                    Some(&permit),
                    Outcome::Neutral,
                    0.0,
                    jitter,
                );
            }
        }
    }
}

async fn wait(seconds: f64) {
    tokio::time::sleep(Duration::from_secs_f64(seconds.clamp(0.01, 0.20))).await;
}

// Non-security jitter in the original +/-15% range; no extra RNG dependency.
fn jitter(delay: f64) -> f64 {
    let fraction = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| f64::from(duration.subsec_nanos()) / 1_000_000_000.0)
        .unwrap_or(0.5);
    delay * (0.85 + 0.30 * fraction)
}
