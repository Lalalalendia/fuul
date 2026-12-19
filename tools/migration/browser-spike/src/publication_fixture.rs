//! Fixed local publication preparation controls. Never submits or visits a real site.
use super::Result;
use playwright_rs::{GotoOptions, Page, WaitUntil};
use serde_json::{Value, json};

const RULATE: &str = "/rulate-fixture";
const BOOSTY: &str = "/boosty-fixture";

fn text<'a>(request: &'a Value, key: &str) -> Result<&'a str> {
    request[key].as_str().ok_or_else(|| format!("missing fixture {key}").into())
}

async fn open(page: &Page, origin: &str, path: &str) -> Result<Value> {
    let url = format!("{origin}{path}");
    let response = page.goto(&url, Some(GotoOptions::new()
        .wait_until(WaitUntil::DomContentLoaded))).await?
        .ok_or("missing fixture response")?;
    if response.status() != 200 || page.url() != url {
        return Err("unconfirmed fixture form".into());
    }
    Ok(json!(path))
}

async fn fill(page: &Page, selector: &str, value: &str) -> Result<Value> {
    let field = page.locator(selector);
    if field.count().await? != 1 || !field.is_visible().await? {
        return Err("fixture field unavailable".into());
    }
    field.fill(value, None).await?;
    Ok(json!(field.input_value(None).await?))
}

async fn choose(page: &Page, selector: &str, value: &str) -> Result<Value> {
    let field = page.locator(selector);
    if field.count().await? != 1 || !field.is_visible().await? {
        return Err("fixture select unavailable".into());
    }
    field.select_option(value, None).await?;
    Ok(json!(field.input_value(None).await?))
}

async fn rulate(page: &Page, action: &str, request: &Value) -> Result<Value> {
    match action {
        "identity" => {
            let value: Value = page.evaluate(r#"() => {
                const menu = document.querySelectorAll('.user-menu');
                if (menu.length !== 1 || menu[0].querySelectorAll('a[href="/logout"]').length !== 1) return null;
                const ids = [...new Set([...menu[0].querySelectorAll('a[href]')].map(a=> {
                    const u = new URL(a.href, location.href);
                    return u.origin === location.origin ? /^\/users\/(\d+)$/.exec(u.pathname)?.[1] : null;
                }).filter(Boolean))];
                return ids.length === 1 ? Number(ids[0]) : null;
            }"#, ()).await?;
            Ok(value)
        }
        "logout_visible" => Ok(json!(page.locator(".user-menu a[href='/logout']").is_visible().await?)),
        "title_visible" => Ok(json!(page.locator("#Chapter_title").is_visible().await?)),
        "title" => fill(page, "#Chapter_title", text(request, "value")?).await,
        "status" => choose(page, "#Chapter_status", text(request, "value")?).await,
        "paid" | "delayed" => {
            let selector = if action == "paid" {"#subscription_fixture"} else {"#post_open_fixture"};
            let field = page.locator(selector);
            if field.count().await? != 1 { return Err("ambiguous fixture checkbox".into()); }
            let checked = request["value"].as_bool().ok_or("missing checked value")?;
            if checked { field.check(None).await?; } else { field.uncheck(None).await?; }
            Ok(json!(field.is_checked().await?))
        }
        "settings" => {
            let value: Value = page.evaluate(r#"() => ({
                title:document.querySelector('#Chapter_title').value.trim(),
                status:document.querySelector('#Chapter_status').value,
                paid:document.querySelector('#subscription_fixture').checked,
                delayed:document.querySelector('#post_open_fixture').checked
            })"#, ()).await?;
            Ok(value)
        }
        _ => Err("unsupported Rulate fixture operation".into()),
    }
}

async fn paragraph(page: &Page, request: &Value) -> Result<Value> {
    let index = request["index"].as_u64().ok_or("missing paragraph index")?;
    if index > 1000 { return Err("fixture paragraph limit".into()); }
    let blocks = page.locator(".ce-paragraph");
    if index == 0 {
        if blocks.count().await? != 1 || !blocks.first().inner_text().await?.is_empty() {
            return Err("fixture editor not empty".into());
        }
        blocks.first().click(None).await?;
    } else {
        if blocks.count().await? as u64 != index { return Err("fixture editor count mismatch".into()); }
        let focused: bool = page.evaluate(
            "() => document.activeElement === document.querySelector('.ce-paragraph:last-child') || document.activeElement === [...document.querySelectorAll('.ce-paragraph')].at(-1)",
            (),
        ).await?;
        if !focused { return Err("fixture editor lost focus".into()); }
        page.keyboard().press("Enter", None).await?;
    }
    let focused: bool = page.evaluate(
        "() => document.activeElement === [...document.querySelectorAll('.ce-paragraph')].at(-1)",
        (),
    ).await?;
    if !focused || blocks.count().await? as u64 != index + 1 {
        return Err("fixture paragraph creation unconfirmed".into());
    }
    let value = text(request, "value")?;
    if !value.is_empty() {
        page.keyboard().insert_text(value).await?;
    }
    let lines: Vec<String> = page.evaluate("() => [...document.querySelectorAll('.ce-paragraph')].map(n=>n.innerText)", ()).await?;
    if lines.last().map(String::as_str) != Some(value) {
        return Err("fixture paragraph readback mismatch".into());
    }
    Ok(json!(lines.len()))
}

async fn boosty(page: &Page, action: &str, request: &Value) -> Result<Value> {
    match action {
        "identity" => {
            let value: Value = page.evaluate("() => ({creator:document.querySelector('#fixture-owner')?.textContent,authenticated:document.querySelectorAll('#fixture-owner').length===1})", ()).await?;
            Ok(value)
        }
        "title_limit" => {
            let value: u64 = page.evaluate("() => document.querySelector('#boosty-title').maxLength", ()).await?;
            Ok(json!(value))
        }
        "title" => fill(page, "#boosty-title", text(request,"value")?).await,
        "access" => choose(page, "#boosty-access", text(request,"value")?).await,
        "level" => choose(page, "#boosty-level", text(request,"value")?).await,
        "tag" => fill(page, "#boosty-tag", text(request,"value")?).await,
        "schedule" => fill(page, "#boosty-schedule", text(request,"value")?).await,
        "paragraph" => paragraph(page, request).await,
        "snapshot" => {
            let value: Value = page.evaluate(r#"() => ({
                creator:document.querySelector('#fixture-owner')?.textContent,
                authenticated:document.querySelectorAll('#fixture-owner').length===1,
                title:document.querySelector('#boosty-title').value,
                access:document.querySelector('#boosty-access').value,
                level:document.querySelector('#boosty-access').value==='subscribers' ? document.querySelector('#boosty-level').value : null,
                tag:document.querySelector('#boosty-tag').value,
                schedule:document.querySelector('#boosty-schedule').value,
                blocks:[...document.querySelectorAll('.ce-paragraph')].map(n=>n.innerText),
                ready:document.querySelector('#fixture-prepare').disabled===false
            })"#, ()).await?;
            Ok(value)
        }
        _ => Err("unsupported Boosty fixture operation".into()),
    }
}

pub(super) async fn perform(page: &Page, origin: &str, request: &Value) -> Result<Value> {
    let site = text(request,"site")?;
    let action = text(request,"action")?;
    let path = match site {
        "rulate" => RULATE,
        "boosty" => BOOSTY,
        _ => return Err("invalid publication fixture".into()),
    };
    if action == "open" { return open(page, origin, path).await; }
    if page.url() != format!("{origin}{path}") {
        return Err("publication fixture scope mismatch".into());
    }
    match site {
        "rulate" => rulate(page, action, request).await,
        "boosty" => boosty(page, action, request).await,
        _ => unreachable!(),
    }
}
