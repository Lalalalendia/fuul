//! Fetch exactly one positively identified statistics period per book.
use fuul_application_core::{
    browser_runtime::WebDriver,
    rulate_publishing::{authenticated_account, PublishClock},
};
use fuul_storage_core::{
    project_store::{
        publishing::sync::{statistics::DailyStat, SyncScope},
        ProjectStore,
    },
    Result,
};
use serde_json::{json, Value};

const SELECT_PERIOD: &str = r#"
const buttons=[...document.querySelectorAll('button[name="period"]')];
const selected=buttons.filter(b=>b.value===arguments[0]);
return selected.length===1 ? selected[0] : null;
"#;

const SNAPSHOT: &str = r#"
const table=document.querySelector('#stat-table');
if (!table || document.readyState!=='complete') return null;
const wanted=String(arguments[0]);
const active=[...document.querySelectorAll('button[name="period"]')].filter(b=>
    b.classList.contains('active') || b.getAttribute('aria-pressed')==='true' ||
    b.getAttribute('aria-selected')==='true' || b.closest('li.active'));
const explicit=new URL(location.href).searchParams.get('period');
const period=active.length===1 ? active[0].value : active.length===0 ? explicit : null;
if (period!==wanted || (explicit!==null && explicit!==wanted)) return null;
const rows=[];
for(const tr of table.querySelectorAll('tbody tr')){
    const cells=[...tr.querySelectorAll('td')].map(td=>(td.textContent||'').trim());
    if(!cells.length) continue;
    if(!/^\d{4}-\d{2}-\d{2}$/.test(cells[0])){
        if(cells.length>=10 && !/^(?:всего|итого|total)$/i.test(cells[0])) return null;
        continue;
    }
    if(cells.length<10) return null;
    rows.push(cells.slice(0,10));
}
return {period,rows};
"#;

fn number(raw: &str) -> String {
    raw.chars()
        .filter(|c| !c.is_whitespace())
        .collect::<String>()
        .replace('−', "-")
}

fn count(raw: &str) -> Result<i64> {
    let v = number(raw);
    if matches!(v.as_str(), "-" | "—") {
        return Ok(0);
    }
    if v.is_empty() || !v.bytes().all(|b| b.is_ascii_digit()) {
        return Err("unrecognized statistics count".into());
    }
    Ok(v.parse()?)
}

fn money(raw: &str) -> Result<f64> {
    let clean = raw.trim().trim_end_matches("руб.").trim_end_matches('₽');
    let v = number(clean).replace(',', ".");
    if matches!(v.as_str(), "-" | "—") {
        return Ok(0.0);
    }
    let parsed = v.parse::<f64>()?;
    if !parsed.is_finite() || parsed.abs() > 1e15 {
        return Err("invalid statistics amount".into());
    }
    Ok(parsed)
}

fn field(row: &Value, index: usize) -> Result<&str> {
    row.get(index)
        .and_then(Value::as_str)
        .ok_or("missing statistics cell".into())
}

fn counts(row: &Value) -> Result<[i64; 7]> {
    let mut result = [0; 7];
    for (out, index) in result.iter_mut().zip([1, 2, 3, 4, 7, 8, 9]) {
        *out = count(field(row, index)?)?;
    }
    Ok(result)
}

fn parse_row(row: &Value) -> Result<DailyStat> {
    let date = field(row, 0)?;
    chrono::NaiveDate::parse_from_str(date, "%Y-%m-%d")?;
    Ok(DailyStat {
        date: date.into(),
        counts: counts(row)?,
        money: [money(field(row, 5)?)?, money(field(row, 6)?)?],
    })
}

fn parse(snapshot: &Value, period: &str) -> Result<Vec<DailyStat>> {
    if snapshot["period"] != period {
        return Err("statistics period not confirmed".into());
    }
    let rows = snapshot["rows"]
        .as_array()
        .ok_or("missing statistics rows")?;
    if rows.is_empty() || rows.len() > 20_000 {
        return Err("empty or oversized statistics period".into());
    }
    rows.iter().map(parse_row).collect()
}

fn check(page: &WebDriver, url: &str, scope: &SyncScope) -> Result<()> {
    if page
        .url()?
        .split(['?', '#'])
        .next()
        .unwrap_or("")
        .trim_end_matches('/')
        != url
        || authenticated_account(page)? != Some(scope.site_user)
    {
        return Err("statistics account or book identity changed".into());
    }
    Ok(())
}

fn wait(clock: &mut impl PublishClock, seconds: f64) -> Result<()> {
    if !clock.wait(seconds) || clock.stopped() {
        return Err("statistics stopped".into());
    }
    Ok(())
}

fn choose_period(
    page: &WebDriver,
    clock: &mut impl PublishClock,
    scope: &SyncScope,
    url: &str,
    period: &str,
) -> Result<()> {
    wait(clock, 1.0)?;
    if !page.script(SNAPSHOT, vec![json!(period)])?.is_null() {
        return Ok(());
    }
    let button = page.script(SELECT_PERIOD, vec![json!(period)])?;
    if button.is_null() {
        return Err("statistics period control unavailable".into());
    }
    check(page, url, scope)?;
    if clock.stopped() {
        return Err("statistics stopped".into());
    }
    page.click(&button)?;
    Ok(())
}

fn await_period(
    page: &WebDriver,
    clock: &mut impl PublishClock,
    scope: &SyncScope,
    url: &str,
    period: &str,
) -> Result<Vec<DailyStat>> {
    for _ in 0..15 {
        wait(clock, 0.75)?;
        check(page, url, scope)?;
        let first = page.script(SNAPSHOT, vec![json!(period)])?;
        if first.is_null() {
            continue;
        }
        wait(clock, 0.35)?;
        let second = page.script(SNAPSHOT, vec![json!(period)])?;
        check(page, url, scope)?;
        if first == second {
            return parse(&second, period);
        }
    }
    Err("statistics period or table did not stabilize".into())
}

fn capture(
    page: &WebDriver,
    clock: &mut impl PublishClock,
    scope: &SyncScope,
    period: &str,
) -> Result<Vec<DailyStat>> {
    let url = format!("https://tl.rulate.ru/book/{}/stat", scope.book);
    if clock.stopped() {
        return Err("statistics stopped".into());
    }
    page.navigate(&url, 25_000)?;
    check(page, &url, scope)?;
    choose_period(page, clock, scope, &url, period)?;
    await_period(page, clock, scope, &url, period)
}

pub(super) fn sync(
    store: &mut ProjectStore,
    page: &WebDriver,
    clock: &mut impl PublishClock,
    scope: &SyncScope,
) -> Result<usize> {
    let full = store.rulate_statistics_needs_history(scope)?;
    let rows = capture(page, clock, scope, if full { "0" } else { "2" })?;
    if clock.stopped() {
        return Err("statistics stopped before persistence".into());
    }
    store.save_rulate_statistics(scope, full, &rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_observed_period_and_reject_malformed_values() {
        let mut snapshot = json!({"period":"2","rows":[["2026-12-18","1 200","2","3","4","12,50 ₽","−1,25","5","6","—"]]});
        let rows = parse(&snapshot, "2").unwrap();
        assert_eq!(rows[0].counts, [1200, 2, 3, 4, 5, 6, 0]);
        assert_eq!(rows[0].money, [12.5, -1.25]);
        assert!(parse(&snapshot, "0").is_err());
        snapshot["rows"][0][5] = json!("not a number");
        assert!(parse(&snapshot, "2").is_err());
    }
}
