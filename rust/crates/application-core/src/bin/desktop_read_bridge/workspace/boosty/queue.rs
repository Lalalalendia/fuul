//! Exact reviewed deferred queue. A second admission follows real reference verification.
use super::{account, evidence::Evidence};
use super::super::{rulate_auth::cancellation, rulate_job::{local_time, request}};
use chrono::{DateTime, NaiveDateTime, Offset, TimeZone, Utc};
use chrono_tz::Tz;
use fuul_application_core::{
    boosty_publishing::{
        run_boosty_reviewed_queue, BoostyQueueEvent, BoostyQueueReport, BoostyQueueStop,
        Control, PublishResult,
    },
    desktop_job_wire::{acknowledge, emit},
};
use fuul_storage_core::{
    project_store::publication_review::{BoostyReviewRequest, PublicationReview},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    path::Path,
    sync::{atomic::{AtomicBool, Ordering}, Arc},
    time::SystemTime,
};

pub(super) struct Clock {
    timezone: Tz,
    pub(super) stop: Arc<AtomicBool>,
}

fn utc() -> DateTime<Utc> {
    DateTime::<Utc>::from(SystemTime::now())
}

impl Clock {
    pub(super) fn new(zone: &str, now: &str) -> Result<Self> {
        let timezone: Tz = zone.parse()?;
        let declared = local_time(now)?;
        let clock = Self { timezone, stop:Arc::new(AtomicBool::new(false)) };
        if (clock.local_now()-declared).num_seconds().unsigned_abs() > 120 {
            return Err("Boosty local clock and timezone differ".into());
        }
        Ok(clock)
    }

    fn validate_dates(&self, review: &PublicationReview) -> Result<()> {
        for row in review.summary["items"].as_array().ok_or("missing Boosty plan")? {
            let raw = row["scheduled_at"].as_str().ok_or("missing schedule")?;
            let date = NaiveDateTime::parse_from_str(raw,"%Y-%m-%dT%H:%M")
                .or_else(|_| NaiveDateTime::parse_from_str(raw,"%Y-%m-%dT%H:%M:%S"))?;
            if self.timezone.from_local_datetime(&date).single().is_none() {
                return Err("ambiguous or nonexistent local schedule".into());
            }
        }
        Ok(())
    }
}

impl Control for Clock {
    fn stopped(&self) -> bool { self.stop.load(Ordering::Acquire) }
    fn local_now(&self) -> NaiveDateTime { utc().with_timezone(&self.timezone).naive_local() }
    fn verify_browser_clock(&self, epoch_ms: i64, offset_minutes: i64) -> std::result::Result<(),String> {
        let current = utc();
        let offset = current.with_timezone(&self.timezone).offset().fix().local_minus_utc();
        if current.timestamp_millis().abs_diff(epoch_ms)>120_000
            || offset_minutes.checked_mul(-60) != Some(i64::from(offset))
        {
            return Err("Boosty browser clock or timezone differs".into());
        }
        Ok(())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    selection: BoostyReviewRequest,
    expected: String,
    consent: String,
    evidence: Evidence,
    timezone: String,
    now: String,
}

fn terminal(req: &Request, state: &str, saved: usize, rows: Value, closed: bool) -> Result<()> {
    emit(&json!({"event":"boosty_finished","action":"publish","account":req.selection.account,
        "project":req.selection.project,"fingerprint":req.expected,"status":state,
        "total":req.selection.posts.len(),"saved":saved,"result":rows,"worker_closed":closed}))
}

fn result(req: &Request, report: BoostyQueueReport) -> Result<()> {
    let state = match report.reason {
        BoostyQueueStop::Completed => "FINISHED",
        BoostyQueueStop::Cancelled => "STOPPED",
        BoostyQueueStop::FailedBeforeClick | BoostyQueueStop::NeedsReview
        | BoostyQueueStop::WorkerFault { .. } => "REVIEW_REQUIRED",
    };
    let saved = report.confirmed();
    let closed = report.cleanup_warning.is_none();
    let rows = report.results.into_iter().map(|(id,outcome)| {
        let state = match outcome {
            PublishResult::Scheduled { .. } => "scheduled",
            PublishResult::Cancelled => "cancelled",
            PublishResult::Failed(_) => "failed",
            PublishResult::Uncertain(_) => "uncertain",
        };
        json!({"id":id,"status":state})
    }).collect::<Vec<_>>();
    terminal(req,state,saved,json!({"results":rows}),closed)
}

pub(super) fn run(root: &Path, owner: i64, project: i64, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    if req.consent != "PUBLISH_VERIFIED_BOOSTY_QUEUE" || req.selection.project != project
        || req.selection.account <= 0 || req.selection.posts.is_empty() || req.selection.posts.len()>32
    {
        return Err("explicit scoped Boosty queue required".into());
    }
    let mut clock = Clock::new(&req.timezone,&req.now)?;
    let mut writer = account::writer(root)?;
    let store = writer.workspace_publication_store()?;
    if store.get_project(project)?["account_id"] != owner {
        return Err("Boosty project outside selected Rulate owner".into());
    }
    let review = store.review_boosty(&req.selection,&clock.local_now().format("%Y-%m-%dT%H:%M:%S").to_string())?;
    review.require(&req.expected)?;
    clock.validate_dates(&review)?;
    let profile = account::native_profile(root,store,req.selection.account)?;
    req.evidence.reference(profile.creator())?;
    let total = req.selection.posts.len();
    if !acknowledge("boosty_admit",0,total)? {
        return terminal(&req,"CANCELLED",0,Value::Null,true);
    }
    if !req.evidence.verify(root,&profile,driver)? {
        return terminal(&req,"REVIEW_REQUIRED",0,json!({"reason":"reference_not_verified"}),true);
    }
    if !acknowledge("boosty_verified",0,total)? {
        return terminal(&req,"CANCELLED",0,Value::Null,true);
    }
    clock.stop = cancellation();
    let report = run_boosty_reviewed_queue(store,&req.selection,&req.expected,&clock,
        account::config(root,driver)?,req.evidence.selectors(), |event| {
            if let BoostyQueueEvent::PostStarted { post_id,position,total } = event {
                let _ = emit(&json!({"event":"boosty_progress","id":post_id,"position":position,"total":total}));
            }
        })?;
    drop(writer);
    result(&req,report)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn current_calendar_and_browser_offset_must_agree() {
        let now=utc().naive_utc().format("%Y-%m-%dT%H:%M:%S").to_string();
        let clock=Clock::new("UTC",&now).unwrap();
        assert!(clock.verify_browser_clock(utc().timestamp_millis(),0).is_ok());
        assert!(clock.verify_browser_clock(utc().timestamp_millis(),60).is_err());
        assert!(Clock::new("invalid-timezone",&now).is_err());
        assert!(Clock::new("UTC","2000-01-01T00:00:00").is_err());
    }
}
