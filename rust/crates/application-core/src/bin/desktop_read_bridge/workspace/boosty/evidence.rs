//! Operator-reviewed selectors must work on an already existing scheduled post.
use super::super::{rulate_auth::cancellation, rulate_job::request};
use super::{accounts, clock::Clock, environment};
use fuul_application_core::{
    boosty_publishing::{sync_boosty_levels, BoostyDomEvidence, BoostyProfile, Receipt},
    desktop_job_wire::acknowledge,
};
use fuul_source_core::boosty::canonical_url;
use fuul_storage_core::Result;
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Evidence {
    creator: String,
    owner_link: String,
    post_root: String,
    post_title: String,
    post_schedule: String,
    reference_url: String,
    reference_title: String,
    reference_schedule: String,
}

impl Evidence {
    pub(super) fn selectors(&self) -> BoostyDomEvidence<'_> {
        BoostyDomEvidence {
            owner_link: &self.owner_link,
            post_root: &self.post_root,
            post_title: &self.post_title,
            post_schedule: &self.post_schedule,
        }
    }

    pub(super) fn reference(&self, creator: &str) -> Result<Receipt> {
        self.selectors().validate()?;
        if self.creator != creator
            || self.reference_title.trim().is_empty()
            || self.reference_title.len() > 1024
        {
            return Err("reference creator or title differs".into());
        }
        let url = canonical_url(&self.reference_url, creator)
            .map_err(|_| "reference URL outside selected creator")?;
        let date =
            chrono::NaiveDateTime::parse_from_str(&self.reference_schedule, "%Y-%m-%dT%H:%M")
                .or_else(|_| {
                    chrono::NaiveDateTime::parse_from_str(
                        &self.reference_schedule,
                        "%Y-%m-%dT%H:%M:%S",
                    )
                })?;
        Ok(Receipt {
            url,
            title: self.reference_title.trim().into(),
            scheduled_at: Some(date),
        })
    }

    pub(super) fn verify(
        &self,
        root: &Path,
        profile: &BoostyProfile,
        driver: &Path,
    ) -> Result<bool> {
        let reference = self.reference(profile.creator())?;
        let mut session = profile.launch(environment::config(root, driver)?)?;
        let observed =
            self.selectors()
                .verify_reference(session.page()?, profile.creator(), &reference);
        session.close()?;
        Ok(observed.is_ok())
    }
}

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
        clock.stop = cancellation();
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
