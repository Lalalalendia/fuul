//! Continuous local calendar and independent browser clock validation.
use super::super::super::{rulate_auth::cancellation, rulate_job::local_time};
use chrono::{DateTime, NaiveDateTime, Offset, TimeZone, Utc};
use chrono_tz::Tz;
use fuul_application_core::boosty_publishing::Control;
use fuul_storage_core::{project_store::publication_review::PublicationReview, Result};
use std::{
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::SystemTime,
};

pub(super) struct Clock {
    timezone: Tz,
    stop: Arc<AtomicBool>,
}

fn utc() -> DateTime<Utc> {
    DateTime::<Utc>::from(SystemTime::now())
}

impl Clock {
    pub(super) fn new(zone: &str, now: &str) -> Result<Self> {
        let timezone: Tz = zone.parse()?;
        let declared = local_time(now)?;
        let clock = Self {
            timezone,
            stop: Arc::new(AtomicBool::new(false)),
        };
        if (clock.local_now() - declared).num_seconds().unsigned_abs() > 120 {
            return Err("Boosty local clock and timezone differ".into());
        }
        Ok(clock)
    }

    pub(super) fn arm(&mut self) {
        self.stop = cancellation();
    }

    pub(super) fn validate_dates(&self, review: &PublicationReview) -> Result<()> {
        for row in review.summary["items"]
            .as_array()
            .ok_or("missing Boosty plan")?
        {
            let raw = row["scheduled_at"].as_str().ok_or("missing schedule")?;
            let date = NaiveDateTime::parse_from_str(raw, "%Y-%m-%dT%H:%M")
                .or_else(|_| NaiveDateTime::parse_from_str(raw, "%Y-%m-%dT%H:%M:%S"))?;
            if self.timezone.from_local_datetime(&date).single().is_none() {
                return Err("ambiguous or nonexistent local schedule".into());
            }
        }
        Ok(())
    }
}

impl Control for Clock {
    fn stopped(&self) -> bool {
        self.stop.load(Ordering::Acquire)
    }
    fn local_now(&self) -> NaiveDateTime {
        utc().with_timezone(&self.timezone).naive_local()
    }
    fn verify_browser_clock(
        &self,
        epoch_ms: i64,
        offset_minutes: i64,
    ) -> std::result::Result<(), String> {
        let current = utc();
        let offset = current
            .with_timezone(&self.timezone)
            .offset()
            .fix()
            .local_minus_utc();
        if current.timestamp_millis().abs_diff(epoch_ms) > 120_000
            || offset_minutes.checked_mul(-60) != Some(i64::from(offset))
        {
            return Err("Boosty browser clock or timezone differs".into());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn current_calendar_and_browser_offset_must_agree() {
        let now = utc().naive_utc().format("%Y-%m-%dT%H:%M:%S").to_string();
        let clock = Clock::new("UTC", &now).unwrap();
        assert!(clock
            .verify_browser_clock(utc().timestamp_millis(), 0)
            .is_ok());
        assert!(clock
            .verify_browser_clock(utc().timestamp_millis(), 60)
            .is_err());
        assert!(Clock::new("invalid-timezone", &now).is_err());
        assert!(Clock::new("UTC", "2000-01-01T00:00:00").is_err());
    }
}
