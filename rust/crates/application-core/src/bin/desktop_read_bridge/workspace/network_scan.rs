//! Account-bound linked-network scan and reviewed add-only execution.
#[path = "network_scan/network_apply.rs"]
mod network_apply;
use super::{
    paths::check,
    rulate_auth::{account_identity, cancellation, config},
};
use fuul_application_core::{browser_runtime::BrowserSession, linked_network_browser};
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

pub(super) fn run(root: &Path, driver: &Path) -> Result<()> {
    let req = request()?;
    if req.selected.len() < 2 || req.selected.len() > 1000 {
        return Err("invalid linked-network selection".into());
    }
    check(root)?;
    let root = root.canonicalize()?;
    let db = root.join("projects.sqlite3");
    let (owner, user) = linked_network::browser_binding(&db, &req.site, req.scope)?;
    let catalog = linked_network::catalog(&db, &req.site, req.scope)?;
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
    let reviewed = match req.op.as_str() {
        "scan"
            if req.reviewed.is_none()
                && req.consent.is_none()
                && req.expected_owner.is_none()
                && req.expected_user.is_none() =>
        {
            None
        }
        "apply"
            if req.consent.as_deref() == Some("APPLY_REVIEWED_NETWORK")
                && req.expected_owner == Some(owner)
                && req.expected_user == Some(user) =>
        {
            Some(network_apply::validate(
                &db,
                &req.site,
                req.scope,
                &selected,
                req.reviewed.ok_or("missing reviewed network")?,
            )?)
        }
        _ => return Err("invalid or unreviewed network operation".into()),
    };
    let (login, _) = account_identity(&root, owner)?;
    let config = config(&root, owner, &login, driver, false)?;
    let stop = cancellation();
    let cancelled = || stop.load(Ordering::Acquire);
    if cancelled() {
        return Err("network operation cancelled".into());
    }
    let mut browser = BrowserSession::launch_saved(config)?;
    let result = (|| -> Result<Value> {
        linked_network_browser::authorize(browser.page()?, &req.site, user, &cancelled)?;
        if let Some(reviewed) = reviewed {
            return network_apply::execute(
                browser.page()?,
                &db,
                &req.site,
                req.scope,
                (owner, user),
                reviewed,
                &cancelled,
            );
        }
        let mut observations = BTreeMap::new();
        for book in selected {
            let rows =
                linked_network_browser::read(browser.page()?, &req.site, user, book, &cancelled)?;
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
        if cancelled()
            || linked_network::browser_binding(&db, &req.site, req.scope)? != (owner, user)
        {
            return Err("scan cancelled or account binding changed".into());
        }
        let mut result = linked_network::preview_observed(
            &db,
            &req.site,
            req.scope,
            &observations,
            &timestamp(),
        )?;
        result["account_owner"] = json!(owner);
        result["account_user"] = json!(user);
        Ok(result)
    })();
    let closed = browser.close();
    let mut result = result?;
    result["browser_closed"] = json!(closed.is_ok());
    if closed.is_err() && req.op == "scan" {
        return Err("network browser cleanup failed".into());
    }
    println!("{}", serde_json::to_string(&result)?);
    Ok(())
}
