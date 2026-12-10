//! Native Boosty controls and evidence-gated single-post adapter.
mod adapter;
mod controls;
mod editor;
mod evidence;
mod schedule;
mod subscriptions;
mod tags;

use super::page::{BrowserResult, Control, FormSnapshot};
use crate::browser_runtime::WebDriver;
use serde_json::{json, Value};
use std::time::{Duration, Instant};

const TITLE: &str =
    r#"[data-test-id="TITLE"]:is(input,textarea),[data-test-id="TITLE"] :is(input,textarea)"#;
const EDITOR: &str = r#"[data-test-id="RICHEDITOR:EDITOR_JS"]"#;

#[derive(Debug, Eq, PartialEq)]
pub enum TagResult {
    Applied(String),
    Skipped,
}

/// Trusted, reviewed selectors from an authenticated DOM capture. No
/// default is provided because the frozen Python client does not prove
/// signed-in creator identity or the exact persisted scheduled date.
#[derive(Clone, Copy)]
pub struct BoostyDomEvidence {
    pub owner_link: &'static str,
    pub post_root: &'static str,
    pub post_title: &'static str,
    pub post_schedule: &'static str,
}

/// One browser instance per attempted post. Unknown DOM evidence fails closed.
pub struct BoostyBrowser<'a> {
    page: &'a WebDriver,
    control: &'a dyn Control,
    creator: String,
    evidence: BoostyDomEvidence,
    form: Option<BoostyForm<'a>>,
    verified: Option<FormSnapshot>,
    attempted: bool,
}

pub struct BoostyForm<'a> {
    page: &'a WebDriver,
    url: String,
}

impl<'a> BoostyForm<'a> {
    /// Open only the selected creator's new-post form. The URL and form
    /// controls are NOT proof of the signed-in creator's identity.
    pub fn open(page: &'a WebDriver, creator: &str) -> BrowserResult<Self> {
        if creator.is_empty()
            || !creator
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        {
            return Err("invalid Boosty creator".into());
        }
        let url = format!("https://boosty.to/{creator}/new-post");
        page.navigate(&url, 60_000)?;
        let form = Self { page, url };
        form.wait_ready()?;
        Ok(form)
    }

    fn scope(&self) -> BrowserResult<()> {
        if self.page.url()?.trim_end_matches('/') != self.url {
            return Err("Boosty new-post form scope changed".into());
        }
        Ok(())
    }

    fn script(&self, script: &str, args: Vec<Value>) -> BrowserResult<Value> {
        self.scope()?;
        self.page.script(script, args)
    }

    fn unique(&self, selector: &str) -> BrowserResult<Option<Value>> {
        let v = self.script(
            r#"const nodes=[...document.querySelectorAll(arguments[0])].filter(e=>{
                const r=e.getBoundingClientRect(),s=getComputedStyle(e);
                return r.width>0&&r.height>0&&s.visibility==='visible'&&s.display!=='none';
            });
            return nodes.length===1 ? nodes[0] : null;"#,
            vec![json!(selector)],
        )?;
        Ok((!v.is_null()).then_some(v))
    }

    fn required(&self, selector: &str) -> BrowserResult<Value> {
        self.unique(selector)?
            .ok_or("missing or ambiguous Boosty control".into())
    }

    fn wait_ready(&self) -> BrowserResult<()> {
        poll(Duration::from_secs(12), || {
            Ok(self.unique(TITLE)?.is_some() && self.unique(EDITOR)?.is_some())
        })
    }

    fn replace(&self, element: &Value, value: &str) -> BrowserResult<()> {
        self.scope()?;
        self.page.clear(element)?;
        self.page.click(element)?;
        if self.script(
            "return document.activeElement===arguments[0];",
            vec![element.clone()],
        )? != true
        {
            return Err("Boosty input focus not confirmed".into());
        }
        self.page.insert_text(value)
    }

    pub fn title_limit(&self) -> BrowserResult<Option<usize>> {
        let title = self.required(TITLE)?;
        let value = self.script("return arguments[0].maxLength;", vec![title])?;
        let limit = value.as_i64().ok_or("invalid title limit")?;
        if limit < 0 {
            Ok(None)
        } else {
            Ok(Some(
                usize::try_from(limit).map_err(|_| "invalid title limit")?,
            ))
        }
    }

    pub fn read_title(&self) -> BrowserResult<String> {
        let title = self.required(TITLE)?;
        self.script("return arguments[0].value;", vec![title])?
            .as_str()
            .map(str::to_owned)
            .ok_or("invalid Boosty title readback".into())
    }

    /// The publication protocol applies explicit and observed title limits.
    pub fn set_title(&self, title: &str) -> BrowserResult<String> {
        self.replace(&self.required(TITLE)?, title)?;
        std::thread::sleep(Duration::from_millis(150));
        self.read_title()
    }
}

fn poll(limit: Duration, mut check: impl FnMut() -> BrowserResult<bool>) -> BrowserResult<()> {
    let start = Instant::now();
    loop {
        if check()? {
            return Ok(());
        }
        if start.elapsed() >= limit {
            return Err("Boosty DOM confirmation timeout".into());
        }
        std::thread::sleep(Duration::from_millis(100).min(limit.saturating_sub(start.elapsed())));
    }
}

#[cfg(test)]
mod tests;
