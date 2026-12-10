//! Explicit numeric pagination. Never follow unrelated chapter or advertisement links.
use super::access::{authorized, evaluate};
use crate::rulate_publishing::{browser::RulatePage, runner::PublishClock};
use fuul_source_core::rulate_snapshot::inspect;
use fuul_storage_core::project_store::publishing::sync::{SyncScope, TextTarget};
use serde_json::{json, Value};

const INITIAL: &str = r#"() => {
    const extract=doc=>Array.from(doc.querySelectorAll('td.t > div > div.text, div.text'))
        .filter(el=>!el.parentElement?.closest('div.text'))
        .map(el=>(el.innerHTML||'').trim())
        .filter(h=>h && !h.includes('Скачать') && !(h.includes('tl.rulate.ru/book/')&&h.includes('<table')));
    const links=Array.from(document.querySelectorAll('div.chic-pages a'));
    const byNumber=new Map();
    for(const a of links) {
        const label=(a.textContent||'').trim();
        if(!/^\d+$/.test(label)) continue;
        const n=Number(label);
        const u=new URL(a.getAttribute('href'),location.href);
        if(!Number.isSafeInteger(n)||n<=0||n>200 || u.origin!==location.origin ||
            u.pathname.replace(/\/$/,'')!==location.pathname.replace(/\/$/,'') ||
            u.hash || !u.search && u.href!==location.href) return null;
        if(byNumber.has(n)&&byNumber.get(n)!==u.href) return null;
        byNumber.set(n,u.href);
    }
    const pages=Array.from(byNumber.entries()).sort((a,b)=>a[0]-b[0]);
    if(pages.length && (pages.some((p,i)=>p[0]!==i+1) || pages[0][1]!==location.href ||
        new Set(pages.map(p=>p[1])).size!==pages.length)) return null;
    // A numeric pagination UI that failed to expose a complete first-page
    // mapping is not accepted as a single page.
    if(document.querySelector('div.chic-pages') && !pages.length) return null;
    return {fragments:extract(document),pages:pages.slice(1).map(p=>p[1])};
}"#;

const FETCH: &str = r#"async (url) => {
    const u=new URL(url,location.href);
    if(u.origin!==location.origin || u.pathname.replace(/\/$/,'')!==location.pathname.replace(/\/$/,'')
        || u.hash || !u.search) return null;
    const abort=new AbortController();
    const timer=setTimeout(()=>abort.abort(),20000);
    try {
        const response=await fetch(u.href,{credentials:'same-origin',redirect:'error',signal:abort.signal});
        if(!response.ok) return {status:response.status,fragments:[]};
        if(response.url!==u.href) return null;
        const doc=new DOMParser().parseFromString(await response.text(),'text/html');
        if(!doc.querySelector('a[href*="logout"]')) return null;
        const fragments=Array.from(doc.querySelectorAll('td.t > div > div.text, div.text'))
            .filter(el=>!el.parentElement?.closest('div.text'))
            .map(el=>(el.innerHTML||'').trim())
            .filter(h=>h && !h.includes('Скачать') && !(h.includes('tl.rulate.ru/book/')&&h.includes('<table')));
        return {status:response.status,fragments};
    } finally {clearTimeout(timer);}
}"#;

fn parts(value: &Value) -> Result<Vec<String>, String> {
    let rows = value["fragments"]
        .as_array()
        .filter(|v| !v.is_empty())
        .ok_or("missing chapter fragments")?;
    rows.iter()
        .map(|v| {
            v.as_str()
                .filter(|s| !s.trim().is_empty())
                .map(str::to_owned)
                .ok_or_else(|| "invalid fragment".into())
        })
        .collect()
}

fn fetch_more(
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    value: &Value,
    delay: f64,
    parts_out: &mut Vec<String>,
) -> Result<(), String> {
    let pages = value["pages"]
        .as_array()
        .filter(|v| v.len() <= 199)
        .ok_or("unconfirmed chapter pagination")?;
    for url in pages {
        if clock.stopped() || !clock.wait(delay) {
            return Err("text sync stopped".into());
        }
        let url = url.as_str().ok_or("invalid fragment URL")?;
        let result = evaluate(page, FETCH, json!(url))?;
        let code = result["status"].as_u64().unwrap_or(0);
        if !(200..300).contains(&code) {
            return Err(format!("fragment HTTP {code}; sync stopped"));
        }
        parts_out.extend(parts(&result)?);
    }
    Ok(())
}

pub(super) fn read(
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    scope: &SyncScope,
    target: &TextTarget,
    delay: f64,
) -> Result<String, String> {
    let expected = format!("https://tl.rulate.ru/book/{}/{}", scope.book, target.id());
    if target.url() != expected || target.id() <= 0 {
        return Err("invalid text target".into());
    }
    authorized(page, scope, &expected)?;
    let value = evaluate(page, INITIAL, Value::Null)?;
    let mut html = parts(&value)?;
    fetch_more(page, clock, &value, delay, &mut html)?;
    if clock.stopped() {
        return Err("text sync stopped".into());
    }
    let html = html.join("\n\n");
    let report = inspect(&html);
    if report["suspicious"] != false || report["text_compact"] == "a" {
        return Err("suspect or empty chapter layout; cached text retained".into());
    }
    Ok(html)
}
