//! Read the existing linked-translations editor via the authenticated Chrome profile.
//! The separate add-only adapter requires exact before/after observations.
use crate::browser_runtime::WebDriver;
use reqwest::Url;
use serde_json::Value;
use std::{thread, time::Duration};

pub(crate) type Result<T> = std::result::Result<T, String>;

pub(crate) const DOM: &str = r#"
const forms = document.querySelectorAll('form#form-edit');
const tables = document.querySelectorAll('.for_table_container table');
const form = forms.length === 1 ? forms[0] : null;
const field = form?.querySelector('input[name="BookConnected[connected_id]"]');
const submit = form?.querySelector('button[type="submit"],input[type="submit"]');
const logout = Array.from(document.querySelectorAll('a[href]')).filter(a =>
    a.href.includes('logout') || (a.textContent || '').trim() === 'Выйти');
const menu = logout.length === 1 ?
    logout[0].closest('.dropdown, .dropdown-menu, .user-menu, .account-menu, #user-menu') : null;
const ids = new Set();
if (menu) {
    for (const a of (menu.closest('.dropdown') || menu).querySelectorAll('a[href]')) {
        const u = new URL(a.href, location.href);
        const m = u.pathname.match(/^\/users\/([1-9]\d*)\/?$/);
        if (u.origin === location.origin && m) ids.add(Number(m[1]));
    }
}
const account = ids.size === 1 ? Array.from(ids)[0] : null;
const rows = tables.length === 1 ? Array.from(tables[0].querySelectorAll('tbody tr')) : [];
return {
    url: location.href,
    account: Number.isSafeInteger(account) && account > 0 ? account : null,
    ready: document.readyState !== 'loading',
    blocked: /checking your browser|just a moment|access denied|too many requests/i.test(document.title)
        || !!document.querySelector('#challenge-form,#cf-challenge-running'),
    form_ready: !!(field && submit),
    form_action: form?.getAttribute('action') || '',
    table_count: tables.length,
    rows: rows.length > 10000 ? null : rows.map(row => {
        const a = Array.from(row.querySelectorAll('a[href]')).find(a =>
            /\/book\/[1-9]\d*\/?(?:[?#].*)?$/.test(a.getAttribute('href') || ''));
        return a?.getAttribute('href') || '';
    })
};
"#;

fn host(site: &str) -> Result<&'static str> {
    match site {
        "rulate" => Ok("tl.rulate.ru"),
        "erolate" => Ok("erolate.org"),
        _ => Err("unsupported linked-network site".into()),
    }
}

fn origin(url: &Url, domain: &str) -> bool {
    url.scheme() == "https"
        && url.host_str() == Some(domain)
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
}

pub(crate) fn connected_url(site: &str, book: i64) -> Result<Url> {
    if book <= 0 {
        return Err("invalid network book".into());
    }
    Url::parse(&format!("https://{}/book/{book}/connected", host(site)?))
        .map_err(|error| error.to_string())
}

pub(crate) fn exact_editor(url: &Url, expected: &Url) -> bool {
    origin(url, expected.host_str().unwrap_or(""))
        && url.path().trim_end_matches('/') == expected.path()
        && url.query().is_none()
        && url.fragment().is_none()
}

fn target_id(base: &Url, href: &str) -> Result<i64> {
    let url = base.join(href).map_err(|_| "invalid connected link")?;
    let local = origin(&url, base.host_str().unwrap_or(""));
    let external = origin(&url, "tl.rulate.ru") || origin(&url, "erolate.org");
    if !local && !external {
        return Err("unexpected related-book site".into());
    }
    let raw = url
        .path()
        .trim_end_matches('/')
        .strip_prefix("/book/")
        .ok_or("invalid connected book path")?;
    let id = raw
        .parse::<i64>()
        .ok()
        .filter(|&id| id > 0 && id.to_string() == raw)
        .ok_or("invalid connected book identity")?;
    Ok(if local { id } else { -id })
}

fn check_editor(site: &str, account: i64, book: i64, value: &Value) -> Result<Url> {
    let expected = connected_url(site, book)?;
    let url = Url::parse(value["url"].as_str().ok_or("missing editor URL")?)
        .map_err(|_| "invalid editor URL")?;
    if account <= 0
        || value["account"].as_i64() != Some(account)
        || !exact_editor(&url, &expected)
        || value["ready"] != true
        || value["blocked"] != false
        || value["form_ready"] != true
        || value["table_count"] != 1
    {
        return Err("related-book editor, identity, or table not confirmed".into());
    }
    let action = url
        .join(value["form_action"].as_str().ok_or("missing form action")?)
        .map_err(|_| "invalid form action")?;
    if value["form_action"] == "" || !exact_editor(&action, &expected) {
        return Err("wrong related-book form".into());
    }
    Ok(url)
}

pub(crate) fn inspect(site: &str, account: i64, book: i64, value: &Value) -> Result<Vec<i64>> {
    let url = check_editor(site, account, book, value)?;
    let rows = value["rows"].as_array().ok_or("missing connected rows")?;
    if rows.len() > 10_000 {
        return Err("oversized related-book table".into());
    }
    let mut targets = Vec::new();
    for row in rows {
        let target = target_id(&url, row.as_str().ok_or("invalid connected row")?)?;
        if target == book {
            return Err("unexpected self-link".into());
        }
        targets.push(target);
    }
    targets.sort_unstable();
    Ok(targets)
}

/// Confirm the selected account before opening any selected editor.
pub fn authorize(
    page: &WebDriver,
    site: &str,
    account: i64,
    stop: &dyn Fn() -> bool,
) -> Result<()> {
    let domain = host(site)?;
    if account <= 0 || stop() {
        return Err("invalid or cancelled network account".into());
    }
    page.navigate(&format!("https://{domain}/"), 25_000)?;
    for _ in 0..20 {
        if stop() {
            return Err("network scan cancelled".into());
        }
        let value = page.script(DOM, vec![])?;
        let url = Url::parse(value["url"].as_str().ok_or("missing browser URL")?)
            .map_err(|_| "invalid browser URL")?;
        if !origin(&url, domain) || value["blocked"] == true {
            return Err("network account page unavailable".into());
        }
        if let Some(id) = value["account"].as_i64() {
            return if id == account {
                Ok(())
            } else {
                Err("wrong network account".into())
            };
        }
        thread::sleep(Duration::from_millis(350));
    }
    Err("network account identity not confirmed".into())
}

pub fn read(
    page: &WebDriver,
    site: &str,
    account: i64,
    book: i64,
    stop: &dyn Fn() -> bool,
) -> Result<Vec<i64>> {
    let expected = connected_url(site, book)?;
    if stop() {
        return Err("network scan cancelled".into());
    }
    page.navigate(expected.as_str(), 35_000)?;
    let mut first = None;
    for _ in 0..20 {
        if stop() {
            return Err("network scan cancelled".into());
        }
        let value = page.script(DOM, vec![])?;
        if let Ok(rows) = inspect(site, account, book, &value) {
            first = Some(rows);
            break;
        }
        if value["blocked"] == true || value["account"].as_i64().is_some_and(|id| id != account) {
            return Err("browser blocked or wrong account".into());
        }
        thread::sleep(Duration::from_millis(350));
    }
    let first = first.ok_or("related-book editor not confirmed")?;
    thread::sleep(Duration::from_millis(350));
    if stop() {
        return Err("network scan cancelled".into());
    }
    let second = inspect(site, account, book, &page.script(DOM, vec![])?)?;
    let actual = Url::parse(&page.url()?).map_err(|_| "invalid browser URL")?;
    if first != second || !exact_editor(&actual, &expected) {
        return Err("related-book rows changed during observation".into());
    }
    Ok(second)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn fixture(site: &str) -> Value {
        json!({
            "url":connected_url(site, 10).unwrap().as_str(),
            "account":42,"ready":true,"blocked":false,"form_ready":true,
            "form_action":"/book/10/connected","table_count":1,
            "rows":["/book/20/","/book/20/","https://erolate.org/book/10"]
        })
    }

    #[test]
    fn physical_duplicates_and_cross_site_ids_are_preserved() {
        assert_eq!(
            inspect("rulate", 42, 10, &fixture("rulate")).unwrap(),
            vec![-10, 20, 20]
        );
        let mut erolate = fixture("erolate");
        erolate["rows"] = json!(["https://tl.rulate.ru/book/20", "/book/20"]);
        assert_eq!(inspect("erolate", 42, 10, &erolate).unwrap(), vec![-20, 20]);
        erolate["rows"] = json!([]);
        assert!(inspect("erolate", 42, 10, &erolate).unwrap().is_empty());
    }

    #[test]
    fn unknown_form_account_or_link_is_never_an_empty_snapshot() {
        for (field, value) in [
            ("account", json!(99)),
            ("account", Value::Null),
            ("blocked", json!(true)),
            ("table_count", json!(0)),
            ("form_ready", json!(false)),
            ("form_action", json!("https://evil.test/book/10/connected")),
            ("form_action", json!("/book/11/connected")),
            ("form_action", json!("")),
            ("url", json!("https://tl.rulate.ru/login")),
            ("rows", json!(["https://evil.test/book/20"])),
            ("rows", json!(["/book/10"])),
            ("rows", json!([""])),
        ] {
            let mut payload = fixture("rulate");
            payload[field] = value;
            assert!(inspect("rulate", 42, 10, &payload).is_err(), "{field}");
        }
    }
}
