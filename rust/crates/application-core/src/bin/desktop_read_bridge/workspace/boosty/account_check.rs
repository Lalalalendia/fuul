//! Reference-backed authorization and subscription synchronization.
use super::super::super::rulate_job::request;
use super::{accounts, clock::Clock, environment, evidence::Evidence};
use fuul_application_core::{boosty_publishing::sync_boosty_levels, desktop_job_wire::acknowledge};
use fuul_storage_core::Result;
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    consent: String,
    evidence: Evidence,
    timezone: String,
    now: String,
}

pub(super) fn check_account(root: &Path, id: i64, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    let levels = req.consent == "SYNC_VERIFIED_BOOSTY_LEVELS";
    let action = if levels { "levels" } else { "verify" };
    if !levels && req.consent != "VERIFY_BOOSTY_REFERENCE_ONLY" {
        return Err("explicit Boosty reference consent required".into());
    }
    let mut clock = Clock::new(&req.timezone, &req.now)?;
    let mut writer = environment::writer(root)?;
    let store = writer.workspace_publication_store()?;
    let profile = environment::native_profile(root, store, id)?;
    req.evidence.reference(profile.creator())?;
    if !acknowledge("boosty_admit", 0, 1)? {
        return accounts::terminal(action, id, "CANCELLED", Value::Null);
    }
    if !req.evidence.verify(root, &profile, driver)? {
        return accounts::terminal(
            action,
            id,
            "REVIEW_REQUIRED",
            json!({"reason":"reference_not_verified"}),
        );
    }
    if levels {
        if !acknowledge("boosty_verified", 0, 1)? {
            return accounts::terminal(action, id, "CANCELLED", Value::Null);
        }
        clock.arm();
        let rows = sync_boosty_levels(
            store,
            id,
            &clock,
            environment::config(root, driver)?,
            req.evidence.selectors(),
        )?;
        drop(writer);
        accounts::terminal(action, id, "LEVELS_SYNCED", json!({"levels":rows.len()}))
    } else {
        store.boosty_auth_status(id, "authorized")?;
        drop(writer);
        accounts::terminal(
            action,
            id,
            "REFERENCE_VERIFIED",
            json!({"authorization_verified":true}),
        )
    }
}
