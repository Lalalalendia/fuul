//! Read-only element discovery and conservative authenticated account proof.
use super::{Result, RulateBrowser};
use crate::browser_runtime::WebDriver;
use serde_json::{json, Value};

// A deliberately small selector extension for the original Playwright
// button:has-text('...') / a:has-text('...') commands. Never construct JS
// from selector or content strings.
const FIND: &str = r#"
const selectors=arguments[0], visible=arguments[1];
const shown=el=>!!(el.getClientRects().length &&
    getComputedStyle(el).visibility!=='hidden' && getComputedStyle(el).display!=='none');
for (const selector of selectors) {
    const m=selector.match(/^(a|button):has-text\('([^']*)'\)$/);
    const nodes=m ? Array.from(document.querySelectorAll(m[1])).filter(
        el=>(el.textContent||'').includes(m[2])) : document.querySelectorAll(selector);
    for(const el of nodes) if(!visible || shown(el)) return el;
}
return null;
"#;

// Only a unique /users/<id> link in the authenticated logout menu is
// acceptable. A public author/profile link elsewhere on a book page
// cannot establish the signed-in identity. Unknown layouts fail closed.
const ACCOUNT: &str = r#"
if(location.origin!=='https://tl.rulate.ru') return null;
const logout=Array.from(document.querySelectorAll('a[href]')).filter(a=>
    a.href.includes('logout') || (a.textContent||'').trim()==='Выйти');
if(logout.length!==1) return null;
const menu=logout[0].closest('.dropdown, .dropdown-menu, .user-menu, .account-menu, #user-menu');
if(!menu) return null;
const container=menu.closest('.dropdown') || menu;
const ids=new Set();
for(const link of container.querySelectorAll('a[href]')) {
    const url=new URL(link.href,location.href);
    const m=url.pathname.match(/^\/users\/(\d+)\/?$/);
    if(url.origin===location.origin && m) ids.add(Number(m[1]));
}
if(ids.size!==1) return null;
const id=Array.from(ids)[0];
return Number.isSafeInteger(id) && id>0 ? id : null;
"#;

/// Inspect the real authenticated menu, never a public profile link.
pub fn authenticated_account(page: &WebDriver) -> Result<Option<i64>> {
    if !page.url()?.starts_with("https://tl.rulate.ru/") {
        return Ok(None);
    }
    let value = page.script(ACCOUNT, Vec::new())?;
    if value.is_null() {
        return Ok(None);
    }
    value
        .as_i64()
        .filter(|n| *n > 0)
        .map(Some)
        .ok_or("invalid authenticated identity".into())
}

impl RulateBrowser<'_> {
    pub(super) fn find(&self, selectors: &[&str], visible: bool) -> Result<Option<Value>> {
        let value = self
            .page
            .script(FIND, vec![json!(selectors), json!(visible)])?;
        Ok(if value.is_null() { None } else { Some(value) })
    }

    pub(super) fn observed_account(&self) -> Result<Option<i64>> {
        authenticated_account(self.page)
    }

    pub(super) fn account_id(&self) -> Result<Value> {
        let value = json!(self.observed_account()?);
        if value.as_i64() != Some(self.site_user) {
            return Err("authenticated Rulate account not confirmed".into());
        }
        Ok(value)
    }

    pub(super) fn required(
        &self,
        selectors: &[&str],
        visible: bool,
        timeout: u64,
    ) -> Result<Value> {
        self.poll(timeout, || self.find(selectors, visible))?
            .ok_or("required Rulate control not found".into())
    }
}
