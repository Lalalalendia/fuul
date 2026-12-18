//! Read the authenticated account's statistics table. Import only positively observed books.
#[path = "catalog/full.rs"]
mod full;
use super::super::{
    rulate_job::{local_time, request},
    rulate_session::{AuthFailure, Session},
};
use fuul_application_core::{
    browser_runtime::WebDriver,
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::{authenticated_account, PublishClock},
};
use fuul_storage_core::Result;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{collections::BTreeMap, ffi::OsStr, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    consent: String,
    now: String,
}

// The selectors mirror the Python account catalog reader. Do not collect
// arbitrary page links, and never treat absence from this table as deletion.
const SNAPSHOT: &str = r#"
const table=document.querySelector('.for_table_container table');
if(!table) return null;
const rows=Array.from(table.querySelectorAll('tbody tr')).map(tr=>{
    const cell=tr.querySelector('td');
    if(!cell) return null;
    const link=Array.from(cell.querySelectorAll('a[href]')).find(a=>{
        try { const u=new URL(a.href,location.href);
            return u.origin===location.origin && /^\/book\/[1-9]\d*(?:\/stat)?\/?$/.test(u.pathname);
        } catch { return false; }
    });
    let id=link?new URL(link.href).pathname.split('/')[2]:'';
    if(!id) {
        id=cell.getAttribute('data-book-id')||tr.getAttribute('data-book-id')||'';
    }
    if(!id) {
        for(const node of [cell,tr]) {
            for(const attr of ['data-href','onclick']) {
                const value=node.getAttribute(attr)||'';
                const match=value.match(/(?:^|['"])(?:https:\/\/tl\.rulate\.ru)?\/book\/([1-9]\d*)(?:\/stat)?\/?(?:$|['"])/);
                if(match){id=match[1];break;}
            }
            if(id)break;
        }
    }
    if(!/^[1-9]\d*$/.test(id))return null;
    return {id,title:(cell.innerText||cell.textContent||'').replace(/\s+/g,' ').trim()};
});
const paginated=Array.from(document.querySelectorAll('a[rel="next"],.pagination a[href],.pager a[href],.yiiPager a[href]')).some(a=>{
    const p=a.closest('li,span');
    return !(p&&(p.classList.contains('disabled')||p.classList.contains('active'))) &&
        a.getAttribute('aria-disabled')!=='true' && !!a.getAttribute('href') && a.getAttribute('href')!=='#';
})||!!document.querySelector('button.load-more:not([disabled]),a.load-more[href]');
return {rows,paginated};
"#;

fn records(snapshot: &Value) -> Result<Vec<(i64, String)>> {
    let rows = snapshot["rows"]
        .as_array()
        .ok_or("account table not recognized")?;
    if rows.is_empty() || rows.len() > 20_000 {
        return Err("empty or oversized account table".into());
    }
    let mut books = BTreeMap::new();
    for row in rows {
        let Some(id) = row["id"].as_str().and_then(|s| s.parse::<i64>().ok()) else {
            continue;
        };
        let raw = row["title"].as_str().unwrap_or("").trim();
        let title = raw.split_once('/').map_or(raw, |(_, right)| {
            if right.trim().is_empty() {
                raw
            } else {
                right.trim()
            }
        });
        if id > 0 && !title.is_empty() && title.chars().count() <= 500 {
            books.entry(id).or_insert_with(|| title.to_owned());
        }
    }
    if books.is_empty() {
        return Err("no positively identified books".into());
    }
    Ok(books.into_iter().collect())
}

fn check_page(page: &WebDriver, url: &str, site_id: i64) -> Result<()> {
    if page
        .url()?
        .split(['?', '#'])
        .next()
        .unwrap_or("")
        .trim_end_matches('/')
        != url
    {
        return Err("account statistics page not confirmed".into());
    }
    if authenticated_account(page)? != Some(site_id) {
        return Err(AuthFailure::WrongAccount.into());
    }
    Ok(())
}

fn read_catalog(page: &WebDriver, clock: &mut impl PublishClock, site_id: i64) -> Result<Value> {
    let url = format!("https://tl.rulate.ru/users/{site_id}/stat");
    page.navigate(&url, 25_000)?;
    check_page(page, &url, site_id)?;
    for _ in 0..15 {
        if !clock.wait(1.0) {
            return Err(AuthFailure::Cancelled.into());
        }
        let first = page.script(SNAPSHOT, vec![])?;
        if records(&first).is_err() {
            continue;
        }
        if !clock.wait(0.35) {
            return Err(AuthFailure::Cancelled.into());
        }
        let second = page.script(SNAPSHOT, vec![])?;
        check_page(page, &url, site_id)?;
        if first == second {
            return Ok(second);
        }
    }
    Err("account catalog did not stabilize".into())
}

pub(super) fn run(root: &Path, owner: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    let synchronize = match req.consent.as_str() {
        "IMPORT_RULATE_ACCOUNT_BOOKS" => false,
        "SYNC_RULATE_ACCOUNT_CATALOG" => true,
        _ => return Err("explicit account import consent required".into()),
    };
    let now = local_time(&req.now)?;
    let (session, mut writer) = Session::open_account(root, owner)?;
    if !acknowledge("sync_toc", 0, 1)? {
        return emit(&json!({"event":"sync_finished","status":"CANCELLED","project":0}));
    }
    let result = session.with_browser(driver, |browser, clock, stop| {
        let snapshot = read_catalog(browser.page()?, clock, session.site_id)?;
        let books = records(&snapshot)?;
        if stop() {
            return Err(AuthFailure::Cancelled.into());
        }
        let mut receipt = writer.import_account_books(session.owner, session.site_id, &books)?;
        receipt["paginated"] = snapshot["paginated"].clone();
        receipt["raw_rows"] = json!(snapshot["rows"].as_array().map_or(0, Vec::len));
        if synchronize {
            return full::sync(
                writer.workspace_publication_store()?,
                browser.page()?,
                clock,
                stop,
                (session.owner, session.site_id),
                now,
                receipt,
            );
        }
        Ok(receipt)
    });
    match result {
        Ok(receipt) => emit(&json!({"event":"sync_finished","status":"SETTLED",
            "project":0,"result":receipt})),
        Err(error) => {
            if let Some(reason) = error.downcast_ref::<AuthFailure>() {
                return emit(&json!({"event":"sync_finished","status":"AUTH_BLOCKED",
                    "project":0,"reason":reason.code(),"account":session.owner}));
            }
            Err(error)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_observed_positive_ids_and_titles_are_importable() {
        let rows = json!({"rows":[null,{"id":"11","title":"Original / Translation"},
            {"id":"11","title":"Duplicate"},{"id":"0","title":"Invalid"},
            {"id":"12","title":"Second"},{"id":"13","title":""}]});
        assert_eq!(
            records(&rows).unwrap(),
            vec![(11, "Translation".into()), (12, "Second".into())]
        );
        assert!(records(&Value::Null).is_err());
    }
}
