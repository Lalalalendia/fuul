//! One account-bound, read-only browser scan for the selected group.
use super::{
    paths::check,
    rulate_auth::{account_identity, cancellation, config},
    rulate_job::request,
};
use fuul_application_core::{browser_runtime::BrowserSession, linked_network_browser};
use fuul_storage_core::{project_store::linked_network, Result};
use serde::Deserialize;
use std::{
    collections::{BTreeMap, BTreeSet},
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
}

pub(super) fn run(root: &Path, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    if req.op != "scan" || req.selected.len() < 2 || req.selected.len() > 1000 {
        return Err("invalid linked-network scan selection".into());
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
        return Err("network scan selection outside account".into());
    }
    let (login, _) = account_identity(&root, owner)?;
    let config = config(&root, owner, &login, driver, false)?;
    let stop = cancellation();
    let cancelled = || stop.load(Ordering::Acquire);
    if cancelled() {
        return Err("network scan cancelled".into());
    }
    let mut browser = BrowserSession::launch_saved(config)?;
    let result = (|| -> Result<BTreeMap<i64, Vec<i64>>> {
        linked_network_browser::authorize(browser.page()?, &req.site, user, &cancelled)?;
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
        Ok(observations)
    })();
    browser.close()?;
    let observations = result?;
    if cancelled() || linked_network::browser_binding(&db, &req.site, req.scope)? != (owner, user) {
        return Err("scan cancelled or account binding changed".into());
    }
    let now = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let result = linked_network::preview_observed(&db, &req.site, req.scope, &observations, &now)?;
    println!("{}", serde_json::to_string(&result)?);
    Ok(())
}
