//! Bridge the native form to the journaled application protocol.
use super::{schedule::check_future, BoostyBrowser, BoostyDomEvidence, BoostyForm};
use crate::{
    boosty_publishing::page::{
        Access, BoostyPage, BrowserResult, Control, FormIdentity, FormSnapshot, Receipt,
    },
    browser_runtime::WebDriver,
};
use chrono::NaiveDateTime;

impl<'a> BoostyBrowser<'a> {
    pub fn new(
        page: &'a WebDriver,
        control: &'a dyn Control,
        creator: &str,
        evidence: BoostyDomEvidence<'a>,
    ) -> BrowserResult<Self> {
        evidence.validate()?;
        if creator.is_empty()
            || !creator
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        {
            return Err("invalid Boosty creator scope".into());
        }
        Ok(Self {
            page,
            control,
            creator: creator.to_owned(),
            evidence,
            form: None,
            verified: None,
            attempted: false,
        })
    }

    fn form(&self) -> BrowserResult<&BoostyForm<'a>> {
        if self.attempted || self.control.stopped() {
            return Err("Boosty browser submission attempted or stopped".into());
        }
        self.form.as_ref().ok_or("Boosty form not open".into())
    }

    fn guarded_form(&self) -> BrowserResult<&BoostyForm<'a>> {
        let form = self.form()?;
        form.observe_identity(&self.creator, self.evidence.owner_link)?;
        Ok(form)
    }

    fn verify_clock(&self) -> BrowserResult<()> {
        let value = self.page.script(
            "return {epoch:Date.now(),offset:new Date().getTimezoneOffset()};",
            Vec::new(),
        )?;
        self.control.verify_browser_clock(
            value["epoch"].as_i64().ok_or("missing browser clock")?,
            value["offset"].as_i64().ok_or("missing browser offset")?,
        )
    }

    fn read_snapshot(&self) -> BrowserResult<FormSnapshot> {
        let form = self.form()?;
        let identity = form.observe_identity(&self.creator, self.evidence.owner_link)?;
        self.verify_clock()?;
        let access = form.read_access()?;
        if access.requires_one_time_price() {
            return Err("Boosty one-time price not verified; submit blocked".into());
        }
        let level = if access.requires_subscription() {
            Some(form.read_level()?)
        } else {
            None
        };
        Ok(FormSnapshot {
            identity,
            title: form.read_title()?,
            blocks: form.read_body()?,
            access,
            level,
            scheduled_at: form.read_schedule()?,
            submit_ready: form.submit_control()?.is_some(),
        })
    }
}

fn admission(snapshot: &FormSnapshot, control: &dyn Control) -> BrowserResult<()> {
    if !snapshot.submit_ready
        || snapshot.title.trim().is_empty()
        || snapshot.blocks.iter().all(|line| line.trim().is_empty())
    {
        return Err("Boosty submit form incomplete".into());
    }
    let date = snapshot
        .scheduled_at
        .ok_or("Boosty deferred date missing")?;
    check_future(date, control)
}

impl BoostyPage for BoostyBrowser<'_> {
    fn open_form(&mut self, creator: &str) -> BrowserResult<FormIdentity> {
        if self.form.is_some()
            || self.attempted
            || self.control.stopped()
            || creator != self.creator
        {
            return Err("Boosty form reopen or creator mismatch".into());
        }
        let form = BoostyForm::open(self.page, creator)?;
        let identity = form.observe_identity(creator, self.evidence.owner_link)?;
        self.form = Some(form);
        Ok(identity)
    }

    fn title_limit(&mut self) -> BrowserResult<Option<usize>> {
        self.guarded_form()?.title_limit()
    }

    fn set_title(&mut self, title: &str) -> BrowserResult<String> {
        self.verified = None;
        self.guarded_form()?.set_title(title)
    }

    fn set_access(&mut self, access: Access) -> BrowserResult<()> {
        self.verified = None;
        if access.requires_one_time_price() {
            return Err("Boosty one-time price not verified; submit blocked".into());
        }
        self.guarded_form()?.set_access(access)
    }

    fn set_tag(&mut self, tag: &str) -> BrowserResult<()> {
        self.verified = None;
        self.guarded_form()?.set_optional_tag(tag)?;
        Ok(())
    }

    fn set_level(&mut self, level: &str) -> BrowserResult<()> {
        self.verified = None;
        self.guarded_form()?.set_level(level)
    }

    fn set_schedule(&mut self, target: NaiveDateTime) -> BrowserResult<()> {
        self.verified = None;
        self.guarded_form()?.set_schedule(target, self.control)
    }

    fn set_body(&mut self, lines: &[String], control: &dyn Control) -> BrowserResult<()> {
        self.verified = None;
        if self.control.stopped() {
            return Err("Boosty browser stopped".into());
        }
        self.guarded_form()?.set_body(lines, control)
    }

    fn snapshot(&mut self) -> BrowserResult<FormSnapshot> {
        self.verified = None;
        let snapshot = self.read_snapshot()?;
        admission(&snapshot, self.control)?;
        self.verified = Some(snapshot.clone());
        Ok(snapshot)
    }

    fn submit(&mut self) -> BrowserResult<()> {
        let expected = self.verified.take().ok_or("Boosty form not verified")?;
        let actual = self.read_snapshot()?;
        admission(&actual, self.control)?;
        if actual != expected {
            return Err("Boosty form changed after validation".into());
        }
        let button = self
            .guarded_form()?
            .submit_control()?
            .ok_or("Boosty submit control unavailable")?;
        if self.control.stopped() {
            return Err("Boosty cancelled before click".into());
        }
        // Never allow another click through this instance, even on timeout.
        self.attempted = true;
        self.page.click(&button)
    }

    fn receipt(&mut self) -> BrowserResult<Receipt> {
        if !self.attempted {
            return Err("Boosty submit has not been attempted".into());
        }
        self.wait_receipt()
    }
}
