//! Operator-reviewed selectors must work on an already existing scheduled post.
use super::environment;
use fuul_application_core::boosty_publishing::{BoostyDomEvidence, BoostyProfile, Receipt};
use fuul_source_core::boosty::canonical_url;
use fuul_storage_core::Result;
use serde::Deserialize;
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
