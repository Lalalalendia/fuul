//! Monotonic manual browser lease, matching the legacy 15-minute policy.
use std::time::{Duration, Instant};

pub struct ManualLease {
    deadline: Instant,
    ttl: Duration,
    warning: Duration,
    warned: bool,
}

impl ManualLease {
    pub fn new(now: Instant, ttl: u64, warning: u64) -> Option<Self> {
        let ttl = Duration::from_secs(if ttl == 0 { 900 } else { ttl.max(30) });
        let warning = Duration::from_secs(if warning == 0 { 60 } else { warning }.max(1)).min(ttl);
        Some(Self {
            deadline: now.checked_add(ttl)?,
            ttl,
            warning,
            warned: false,
        })
    }

    pub fn renew(&mut self, now: Instant) -> bool {
        let Some(deadline) = now.checked_add(self.ttl) else {
            return false;
        };
        self.deadline = deadline;
        self.warned = false;
        true
    }

    pub fn extend(&mut self, now: Instant, seconds: u64) -> bool {
        let extension = if seconds == 0 {
            self.ttl
        } else {
            Duration::from_secs(seconds.max(30))
        };
        let Some(deadline) = self.deadline.max(now).checked_add(extension) else {
            return false;
        };
        self.deadline = deadline;
        self.warned = false;
        true
    }

    pub fn remaining(&self, now: Instant) -> u64 {
        self.deadline.saturating_duration_since(now).as_secs()
    }

    pub fn take_warning(&mut self, now: Instant) -> Option<u64> {
        let remaining = self.remaining(now);
        if remaining == 0 || remaining > self.warning.as_secs() || self.warned {
            return None;
        }
        self.warned = true;
        Some(remaining)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn legacy_warning_renew_and_expired_extension() {
        let now = Instant::now();
        let mut lease = ManualLease::new(now, 0, 0).unwrap();
        assert_eq!(lease.remaining(now), 900);
        let later = now + Duration::from_secs(850);
        assert_eq!(lease.take_warning(later), Some(50));
        assert_eq!(lease.take_warning(later), None);
        assert!(lease.renew(later));
        assert_eq!(lease.remaining(later), 900);
        let expired = later + Duration::from_secs(1000);
        assert!(lease.extend(expired, 10));
        assert_eq!(lease.remaining(expired), 30);
    }
}
