//! Preserve live paid/delayed/status settings: never select or toggle them.
use super::super::{
    browser::{self as b, Command, Result, RulatePage},
    flow,
};
use fuul_storage_core::project_store::publishing::PublicationTarget;
use serde_json::Value;

const READ: &str = r#"() => {
    const title=document.querySelector('#Chapter_title');
    const status=document.querySelector('#Chapter_status');
    const paid=document.querySelectorAll("input[id^='subscription_']");
    const delayed=document.querySelectorAll("input[id^='post_open_']");
    if(!title || !status || paid.length>1 || delayed.length>1) return null;
    const schedule=Array.from(document.querySelectorAll('input,select')).filter(
        e=>/post_open|scheduled|publish_at|publish_date/i.test(e.id||e.name||'')
    ).map(e=>[e.id,e.name,e.type,e.value,e.type==='checkbox'?e.checked:null]);
    return {title:title.value.trim(),status:status.value,
        paid:paid.length?paid[0].checked:null,delayed:delayed.length?delayed[0].checked:null,schedule};
}"#;

pub(super) fn read(
    page: &mut impl RulatePage,
    target: &PublicationTarget,
    id: i64,
) -> Result<Value> {
    if id <= 0 {
        return Err("invalid existing chapter ID");
    }
    let url = format!("{}/{id}/edit", b::book_url(target.book));
    b::navigate(page, &url, "domcontentloaded")?;
    if b::bare_url(&b::current_url(page)?) != url {
        return Err("wrong remote edit form");
    }
    b::wait(page, "#Chapter_title", "visible")?;
    let value = b::call(
        page,
        Command::Evaluate {
            script: READ,
            argument: Value::Null,
            frame: None,
        },
        "remote metadata read failed",
    )?;
    if !value["title"].is_string() || !value["status"].is_string() || !value["schedule"].is_array()
    {
        return Err("remote chapter settings not confirmed");
    }
    Ok(value)
}

pub(super) fn rename(
    page: &mut impl RulatePage,
    target: &PublicationTarget,
    id: i64,
    title: &str,
) -> Result<()> {
    let expected = format!("{}/{id}/edit", b::book_url(target.book));
    if id <= 0 || b::bare_url(&b::current_url(page)?) != expected {
        return Err("wrong existing chapter form before rename");
    }
    b::unit(
        page,
        Command::Fill {
            selector: "#Chapter_title",
            value: title,
        },
        "chapter rename failed",
    )?;
    b::click(page, &["button[name='yt0']", "button[type='submit']"], true)?;
    // Original Rulate reimport bridge, used only when a title change is needed.
    flow::source_import(page)?;
    let receipt = b::call(
        page,
        Command::WaitChapter {
            book: target.book,
            timeout_ms: 30_000,
        },
        "reimport receipt unavailable",
    )?;
    if receipt.as_str().and_then(|u| b::chapter_id(u, target.book)) != Some(id)
        || b::chapter_id(&b::current_url(page)?, target.book) != Some(id)
    {
        return Err("reimport returned a different chapter");
    }
    Ok(())
}

pub(super) fn verify(before: &Value, after: &Value, title: &str) -> Result<()> {
    if after["title"] != title {
        return Err("remote replacement title was not saved");
    }
    for key in ["paid", "delayed", "status", "schedule"] {
        if before[key] != after[key] {
            return Err("remote chapter settings changed during replacement");
        }
    }
    Ok(())
}
