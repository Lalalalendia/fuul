//! The browser must report independently observed state, never echo requests.
use chrono::NaiveDateTime;

pub type BrowserResult<T> = Result<T, String>;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Access {
    Public,
    Subscribers,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct FormIdentity {
    pub url: String,
    /// Authenticated creator verified from the live site's owner controls.
    pub creator: String,
    pub authenticated: bool,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct FormSnapshot {
    pub identity: FormIdentity,
    pub title: String,
    pub blocks: Vec<String>,
    pub access: Access,
    pub level: Option<String>,
    pub scheduled_at: Option<NaiveDateTime>,
    pub submit_ready: bool,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Receipt {
    pub url: String,
    pub title: String,
    pub scheduled_at: Option<NaiveDateTime>,
}

/// Local wall clock must use the same calendar timezone as the browser.
pub trait Control {
    fn stopped(&self) -> bool;
    fn local_now(&self) -> NaiveDateTime;
}

/// Dedicated, account-bound synchronous browser worker. No hidden submit,
/// paid transactions, automatic retries or navigation to arbitrary hosts.
/// Errors must not include credentials or chapter payloads.
pub trait BoostyPage {
    fn open_form(&mut self, creator: &str) -> BrowserResult<FormIdentity>;
    fn title_limit(&mut self) -> BrowserResult<Option<usize>>;
    /// Return the settled value read from the actual title control.
    fn set_title(&mut self, title: &str) -> BrowserResult<String>;
    fn set_access(&mut self, access: Access) -> BrowserResult<()>;
    fn set_tag(&mut self, tag: &str) -> BrowserResult<()>;
    fn set_level(&mut self, level: &str) -> BrowserResult<()>;
    fn set_schedule(&mut self, target: NaiveDateTime) -> BrowserResult<()>;
    /// Preserve empty paragraph blocks and stop between insertions.
    fn set_body(&mut self, lines: &[String], control: &dyn Control) -> BrowserResult<()>;
    fn snapshot(&mut self) -> BrowserResult<FormSnapshot>;
    /// Exactly one submit attempt. Any error is potentially a remote write.
    fn submit(&mut self) -> BrowserResult<()>;
    /// Bounded wait for a new permalink, post title and actual scheduled date.
    /// Missing evidence or an alert must return an error.
    fn receipt(&mut self) -> BrowserResult<Receipt>;
}
