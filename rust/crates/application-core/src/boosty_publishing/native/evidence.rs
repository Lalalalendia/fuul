//! Observe account identity, publish control and persisted post receipt.
mod decode;
mod dom;

use super::{BoostyBrowser, BoostyDomEvidence, BoostyForm};
use crate::boosty_publishing::page::{BrowserResult, FormIdentity, Receipt};
use fuul_source_core::boosty::canonical_url;
use serde_json::{json, Value};
use std::time::{Duration, Instant};

const SUBMIT: &str = r#"[data-test-id="COMMON_BLOGPOST_BLOGPOSTFORM:PUBLISH_BUTTON"]"#;

impl BoostyDomEvidence<'_> {
    pub fn validate(&self) -> BrowserResult<()> {
        for selector in [
            self.owner_link,
            self.post_root,
            self.post_title,
            self.post_schedule,
        ] {
            if selector.trim().is_empty() || selector.len() > 512 {
                return Err("missing or oversized reviewed Boosty DOM selector".into());
            }
        }
        if self.post_title == self.post_schedule {
            return Err("Boosty receipt fields must be distinct".into());
        }
        Ok(())
    }

    /// Check independently observed owner and receipt fields on a known,
    /// already existing scheduled post. Never mutate the reference post.
    pub fn verify_reference(
        &self,
        page: &crate::browser_runtime::WebDriver,
        creator: &str,
        reference: &Receipt,
    ) -> BrowserResult<()> {
        self.validate()?;
        let form = BoostyForm::open(page, creator)?;
        form.observe_identity(creator, self.owner_link)?;
        let url = canonical_url(&reference.url, creator)
            .map_err(|_| "reference post outside selected creator")?;
        page.navigate(&url, 25_000)?;
        let start = Instant::now();
        loop {
            let current = canonical_url(&page.url()?, creator)
                .map_err(|_| "reference navigation left creator scope")?;
            if current != url {
                return Err("reference post URL changed".into());
            }
            let value = page.script(
                dom::POST,
                vec![
                    json!(self.post_root),
                    json!(self.post_title),
                    json!(self.post_schedule),
                ],
            )?;
            if let Some(observed) = decode::receipt(&value, &url, creator)? {
                if observed.title != reference.title
                    || observed.scheduled_at != reference.scheduled_at
                    || observed.url != url
                {
                    return Err("reference post differs from reviewed evidence".into());
                }
                return Ok(());
            }
            if start.elapsed() >= Duration::from_secs(12) {
                return Err("reference receipt not verified".into());
            }
            std::thread::sleep(Duration::from_millis(250));
        }
    }
}

impl BoostyForm<'_> {
    pub(in crate::boosty_publishing) fn observe_identity(
        &self,
        creator: &str,
        owner_link: &str,
    ) -> BrowserResult<FormIdentity> {
        let value = self.script(dom::OWNER, vec![json!(owner_link)])?;
        decode::identity(&value, creator)
    }

    pub(super) fn submit_control(&self) -> BrowserResult<Option<Value>> {
        let value = self.script(dom::SUBMIT, vec![json!(SUBMIT)])?;
        Ok((!value.is_null()).then_some(value))
    }
}

impl BoostyBrowser<'_> {
    fn receipt_once(&self) -> BrowserResult<Option<Receipt>> {
        let url = self.page.url()?;
        let new_post = format!("https://boosty.to/{}/new-post", self.creator);
        if url.trim_end_matches('/') == new_post {
            if self.page.script(dom::ALERT, Vec::new())? == true {
                return Err("Boosty showed an alert after submit".into());
            }
            return Ok(None);
        }
        // Never inspect the DOM of a different creator or a redirected host.
        let canonical = canonical_url(&url, &self.creator)
            .map_err(|_| "Boosty post receipt outside expected creator scope")?;
        let value = self.page.script(
            dom::POST,
            vec![
                json!(self.evidence.post_root),
                json!(self.evidence.post_title),
                json!(self.evidence.post_schedule),
            ],
        )?;
        decode::receipt(&value, &canonical, &self.creator)
    }

    pub(super) fn wait_receipt(&self) -> BrowserResult<Receipt> {
        let start = Instant::now();
        let limit = Duration::from_secs(45);
        loop {
            if let Some(receipt) = self.receipt_once()? {
                return Ok(receipt);
            }
            if start.elapsed() >= limit {
                return Err("Boosty post receipt not confirmed".into());
            }
            // Stop after submit deliberately does not discard a receipt.
            std::thread::sleep(
                Duration::from_millis(250).min(limit.saturating_sub(start.elapsed())),
            );
        }
    }
}

#[cfg(test)]
mod tests;
