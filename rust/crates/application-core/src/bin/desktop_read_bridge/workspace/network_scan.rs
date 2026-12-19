//! Account-bound linked-network scan and reviewed add-only execution.
#[path = "network_scan/network_apply.rs"]
mod network_apply;
use crate::workspace::{
    paths::check,
    rulate_auth::{account_identity, cancellation, config},
};
use fuul_application_core::{
    browser_runtime::{BrowserSession, WebDriver},
    linked_network_browser,
};
use fuul_storage_core::{project_store::linked_network, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    io::{self, BufRead, Read},
    path::Path,
    sync::atomic::Ordering,
    thread,
    time::{Duration, SystemTime},
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    op: String,
    site: String,
    scope: i64,
    selected: Vec<i64>,
    reviewed: Option<Vec<network_apply::Reviewed>>,
    expected_owner: Option<i64>,
    expected_user: Option<i64>,
    consent: Option<String>,
}

fn request() -> Result<Request> {
    let mut bytes = Vec::new();
    io::stdin()
        .lock()
        .take(1_048_577)
        .read_until(b'\n', &mut bytes)?;
    if bytes.len() > 1_048_576 || bytes.pop() != Some(b'\n') {
        return Err("missing or oversized network request".into());
    }
    Ok(serde_json::from_slice(&bytes)?)
}

fn timestamp() -> String {
    chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339()
}

fn selection(db: &Path, req: &Request) -> Result<BTreeSet<i64>> {
    if req.selected.len() < 2 || req.selected.len() > 1000 {
        return Err("invalid linked-network selection".into());
    }
    let catalog = linked_network::catalog(db, &req.site, req.scope)?;
    let allowed: BTreeSet<_> = catalog["books"]
        .as_array()
        .ok_or("missing network catalog")?
        .iter()
        .filter_map(|row| row["book_id"].as_i64())
        .collect();
    let selected: BTreeSet<_> = req.selected.iter().copied().collect();
    if selected.len() != req.selected.len() || !selected.is_subset(&allowed) {
        return Err("network selection outside account".into());
    }
    Ok(selected)
}

type Review = BTreeMap<i64, network_apply::Reviewed>;

fn admit(
    db: &Path,
    req: &mut Request,
    binding: (i64, i64),
    selected: &BTreeSet<i64>,
) -> Result<Option<Review>> {
    match req.op.as_str() {
        "scan"
            if req.reviewed.is_none()
                && req.consent.is_none()
                && req.expected_owner.is_none()
                && req.expected_user.is_none() =>
        {
            Ok(None)
        }
        "apply"
            if req.consent.as_deref() == Some("APPLY_REVIEWED_NETWORK")
                && req.expected_owner == Some(binding.0)
                && req.expected_user == Some(binding.1) =>
        {
            let reviewed = req.reviewed.take().ok_or("missing reviewed network")?;
            Ok(Some(network_apply::validate(
                db, &req.site, req.scope, selected, reviewed,
            )?))
        }
        _ => Err("invalid or unreviewed network operation".into()),
    }
}

fn scan_books(
    page: &WebDriver,
    db: &Path,
    req: &Request,
    binding: (i64, i64),
    selected: BTreeSet<i64>,
    stop: &dyn Fn() -> bool,
) -> Result<Value> {
    let mut observations = BTreeMap::new();
    for book in selected {
        let rows = linked_network_browser::read(page, &req.site, binding.1, book, stop)?;
        observations.insert(book, rows);
        eprintln!(
            "NETWORK_SCAN_PROGRESS {}/{}",
            observations.len(),
            req.selected.len()
        );
        if observations.len() < req.selected.len() {
            thread::sleep(Duration::from_millis(500));
        }
    }
    if stop() || linked_network::browser_binding(db, &req.site, req.scope)? != binding {
        return Err("scan cancelled or account binding changed".into());
    }
    let mut result =
        linked_network::preview_observed(db, &req.site, req.scope, &observations, &timestamp())?;
    result["account_owner"] = json!(binding.0);
    result["account_user"] = json!(binding.1);
    Ok(result)
}

fn operate(
    browser: &mut BrowserSession,
    db: &Path,
    req: &Request,
    binding: (i64, i64),
    selected: BTreeSet<i64>,
    reviewed: Option<Review>,
    stop: &dyn Fn() -> bool,
) -> Result<Value> {
    let page = browser.page()?;
    linked_network_browser::authorize(page, &req.site, binding.1, stop)?;
    match reviewed {
        Some(reviewed) => {
            network_apply::execute(page, db, &req.site, req.scope, binding, reviewed, stop)
        }
        None => scan_books(page, db, req, binding, selected, stop),
    }
}

fn finish(result: Result<Value>, closed: bool, scan: bool) -> Result<()> {
    let mut result = result?;
    result["browser_closed"] = json!(closed);
    if !closed && scan {
        return Err("network browser cleanup failed".into());
    }
    println!("{}", serde_json::to_string(&result)?);
    Ok(())
}

pub(super) fn run(root: &Path, driver: &Path) -> Result<()> {
    let mut req = request()?;
    check(root)?;
    let root = root.canonicalize()?;
    let db = root.join("projects.sqlite3");
    let binding = linked_network::browser_binding(&db, &req.site, req.scope)?;
    let selected = selection(&db, &req)?;
    let reviewed = admit(&db, &mut req, binding, &selected)?;
    let (login, _) = account_identity(&root, binding.0)?;
    let config = config(&root, binding.0, &login, driver, false)?;
    let stop = cancellation();
    let cancelled = || stop.load(Ordering::Acquire);
    if cancelled() {
        return Err("network operation cancelled".into());
    }
    let mut browser = BrowserSession::launch_saved(config)?;
    let result = operate(
        &mut browser,
        &db,
        &req,
        binding,
        selected,
        reviewed,
        &cancelled,
    );
    finish(result, browser.close().is_ok(), req.op == "scan")
}
