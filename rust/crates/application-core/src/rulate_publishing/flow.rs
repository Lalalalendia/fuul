//! Original new-chapter metadata/source/import sequence; exact URL and account checks.
use super::browser::{self as b, Command, Result, RulatePage};
use fuul_storage_core::project_store::publishing::PublicationTarget;

pub(super) struct Form<'a> {
    pub title: &'a str,
    pub paid: bool,
    pub delayed: bool,
}
use serde_json::{json, Value};

const TITLE: &str = "#Chapter_title";
const STATUS: &str = "#Chapter_status";
const PAID: &str = "input[id^='subscription_']";
const DELAYED: &str = "input[id^='post_open_']";
const LOGOUT: &[&str] = &["a[href*='logout']", "a:has-text('Выйти')"];
const META_SAVE: &[&str] = &["button[name='yt0']", "button[type='submit']"];
const NEXT: &[&str] = &["button:has-text('Далее')"];
const IMPORT_SAVE: &[&str] = &["button.btn.save"];
const SOURCE_SCRIPT: &str = r#"() => {
    const el = document.getElementById('TextSource_text');
    if (!el) return false;
    el.value = 'a';
    el.dispatchEvent(new Event('input',{bubbles:true}));
    el.dispatchEvent(new Event('change',{bubbles:true}));
    return true;
}"#;

pub(super) fn authenticate(page: &mut impl RulatePage, target: &PublicationTarget) -> Result<()> {
    let url = b::book_url(target.book);
    b::navigate(page, &url, "domcontentloaded")?;
    if b::bare_url(&b::current_url(page)?) != url
        || !b::visible(page, LOGOUT)?
        || b::call(
            page,
            Command::AccountId,
            "authenticated user ID unavailable",
        )?
        .as_i64()
            != Some(target.site_user)
    {
        return Err("Rulate login or account/book identity mismatch");
    }
    Ok(())
}

fn fill_metadata(page: &mut impl RulatePage, item: &Form<'_>) -> Result<()> {
    b::unit(
        page,
        Command::Fill {
            selector: TITLE,
            value: &item.title,
        },
        "chapter title unavailable",
    )?;
    b::unit(
        page,
        Command::Select {
            selector: STATUS,
            value: "3",
        },
        "chapter status unavailable",
    )?;
    for (selector, checked) in [(PAID, item.paid), (DELAYED, item.delayed)] {
        b::unit(
            page,
            Command::Checked {
                selector,
                checked,
                required: checked,
            },
            "paid/delayed setting unavailable",
        )?;
    }
    b::click(page, META_SAVE, false)
}

pub(super) fn source_import(page: &mut impl RulatePage) -> Result<()> {
    b::wait(page, "#TextSource_text", "visible")?;
    if b::call(
        page,
        Command::Evaluate {
            script: SOURCE_SCRIPT,
            argument: Value::Null,
            frame: None,
        },
        "source placeholder failed",
    )? != true
    {
        return Err("source placeholder not installed");
    }
    b::click(page, NEXT, false)?;
    b::wait(page, "#set_translate", "attached")?;
    b::unit(
        page,
        Command::Checked {
            selector: "#set_translate",
            checked: true,
            required: true,
        },
        "translation import checkbox unavailable",
    )?;
    b::click(page, IMPORT_SAVE, false)
}

/// Caller must durably record create intent before this function. Do not retry
/// this sequence after an ambiguous failure, including a lost final response.
pub(super) fn create(
    page: &mut impl RulatePage,
    target: &PublicationTarget,
    item: &Form<'_>,
) -> Result<i64> {
    let url = format!("{}/0/edit", b::book_url(target.book));
    b::navigate(page, &url, "commit")?;
    if b::bare_url(&b::current_url(page)?) != url {
        return Err("unexpected new chapter form URL");
    }
    fill_metadata(page, item)?;
    source_import(page)?;
    let receipt = b::call(
        page,
        Command::WaitChapter {
            book: target.book,
            timeout_ms: 30_000,
        },
        "remote create receipt unavailable",
    )?;
    let id = receipt
        .as_str()
        .and_then(|u| b::chapter_id(u, target.book))
        .ok_or("invalid remote chapter ID receipt")?;
    if b::chapter_id(&b::current_url(page)?, target.book) != Some(id) {
        return Err("remote create page and receipt differ");
    }
    Ok(id)
}

pub(super) const SETTINGS: &str = r#"() => {
    const title=document.querySelector('#Chapter_title');
    const status=document.querySelector('#Chapter_status');
    if (!title || !status) return null;
    return {title:title.value.trim(),status:status.value,
        paid:!!document.querySelector("input[id^='subscription_']")?.checked,
        delayed:!!document.querySelector("input[id^='post_open_']")?.checked};
}"#;

/// Reused IDs must still point to the intended chapter settings; never
/// label a remote paid/free or delayed chapter with unverified local flags.
pub(super) fn verify_metadata(
    page: &mut impl RulatePage,
    target: &PublicationTarget,
    item: &Form<'_>,
    id: i64,
) -> Result<()> {
    let url = format!("{}/{id}/edit", b::book_url(target.book));
    b::navigate(page, &url, "domcontentloaded")?;
    if b::bare_url(&b::current_url(page)?) != url {
        return Err("wrong remote metadata page");
    }
    b::wait(page, TITLE, "visible")?;
    let row = b::call(
        page,
        Command::Evaluate {
            script: SETTINGS,
            argument: Value::Null,
            frame: None,
        },
        "remote metadata unavailable",
    )?;
    let expected =
        json!({"title":item.title.trim(),"status":"3","paid":item.paid,"delayed":item.delayed});
    if row != expected {
        return Err("remote chapter metadata differs from approved publication");
    }
    Ok(())
}
