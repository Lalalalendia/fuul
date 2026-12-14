//! Explicit bounded live publication pilot; no implicit network launch.
#[path = "rulate_publish/execution.rs"]
mod execution;
use super::{
    paths::check,
    rulate_auth::{account_identity, cancellation, config},
};
use fuul_application_core::{
    browser_runtime::BrowserSession,
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::{PublishClock, PublishPolicy},
};
use fuul_storage_core::{
    project_store::{
        fixture_write::FixtureWriteSession, publication_review::RulateReviewRequest,
        publishing::PublicationPlan, ProjectStore,
    },
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    ffi::OsStr,
    io::{self, BufRead, Read},
    path::Path,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    thread,
    time::{Duration, Instant, SystemTime},
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    selection: RulateReviewRequest,
    expected: String,
    consent: String,
    now: chrono::NaiveDateTime,
}

struct Clock {
    start: Instant,
    stop: Arc<AtomicBool>,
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

fn request() -> Result<Request> {
    let mut bytes = Vec::new();
    io::stdin()
        .lock()
        .take(65537)
        .read_until(b'\n', &mut bytes)?;
    if bytes.len() > 65536 || bytes.pop() != Some(b'\n') {
        return Err("missing or oversized publication request".into());
    }
    Ok(serde_json::from_slice(&bytes)?)
}

fn identity(value: &OsStr) -> Result<i64> {
    let value: i64 = value.to_str().ok_or("invalid identity")?.parse()?;
    if value <= 0 {
        return Err("invalid identity".into());
    }
    Ok(value)
}

fn approve(
    store: &ProjectStore,
    req: &Request,
    owner: i64,
    project: i64,
) -> Result<PublicationPlan> {
    if req.selection.account != owner
        || req.selection.project != project
        || !(1..=32).contains(&req.selection.chapters.len())
        || req.selection.delay_seconds > 3600.0
        || req.selection.spread_seconds != 0.0
        || req.consent != "PUBLISH_RULATE_BATCH"
    {
        return Err("explicit bounded Rulate batch consent required".into());
    }
    let (plan, review) = store.review_rulate(&req.selection)?;
    review.require(&req.expected)?;
    if plan.items.len() != req.selection.chapters.len()
        || plan.items.iter().any(|item| item.remote_id != 0)
    {
        return Err("pilot requires new unlinked chapters".into());
    }
    Ok(plan)
}

fn terminal(req: &Request, status: &str, result: Value) -> Result<()> {
    let saved = result["published"].as_u64().unwrap_or(0);
    emit(&json!({"event":"finished","job_kind":"publication","status":status,
        "fingerprint":req.expected,"total":req.selection.chapters.len(),"saved":saved,"result":result,
        "transport":"live-rulate","production_authority":false,"worker_closed":true}))
}

pub(super) fn run(root: &Path, owner: &OsStr, project: &OsStr, driver: &Path) -> Result<()> {
    check(root)?;
    let root = root.canonicalize()?;
    let (owner, project) = (identity(owner)?, identity(project)?);
    let req = request()?;
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(&root, &timestamp)?;
    let (login, site_id) = account_identity(&root, owner)?;
    let store = writer.workspace_publication_store()?;
    let plan = approve(store, &req, owner, project)?;
    if site_id != plan.target.site_user {
        return Err("account binding changed".into());
    }
    if !acknowledge("publish", 0, plan.items.len())? {
        return terminal(&req, "CANCELLED", Value::Null);
    }
    let stop = cancellation();
    let mut browser = BrowserSession::launch(config(&root, owner, &login, driver, false)?)?;
    let stop_check = || stop.load(Ordering::Acquire);
    let mut clock = Clock {
        start: Instant::now(),
        stop: Arc::clone(&stop),
    };
    let policy = PublishPolicy {
        allow_gaps: req.selection.allow_gaps,
        delay_seconds: req.selection.delay_seconds,
        spread_seconds: 0.0,
    };
    let result = execution::execute(
        store, plan, policy, &mut browser, &mut clock, &stop_check, req.now,
    );
    browser.close()?;
    terminal(&req, "SETTLED", result?)
}
