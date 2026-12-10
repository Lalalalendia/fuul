//! Exact visible text proof after reload, including short non-placeholder chapters.
use super::super::{
    browser::{self as b, Command, Result, RulatePage},
    upload,
};
use fuul_storage_core::project_store::publishing::PublicationTarget;
use serde_json::json;

const SAVED: &str = r#"(html) => {
    const norm=s=>(s||'').replace(/\s+/g,' ').trim();
    const expected=norm(new DOMParser().parseFromString(html,'text/html').body.textContent);
    return !!expected && expected!=='a' &&
        Array.from(document.querySelectorAll('td.t > div > div.text')).some(e=>norm(e.textContent)===expected);
}"#;

fn saved(
    page: &mut impl RulatePage,
    scope: &PublicationTarget,
    id: i64,
    html: &str,
    timeout: u64,
) -> Result<bool> {
    let value = b::call(
        page,
        Command::WaitFor {
            script: SAVED,
            argument: json!(html),
            timeout_ms: timeout,
        },
        "replacement verification unavailable",
    )?;
    if b::chapter_id(&b::current_url(page)?, scope.book) != Some(id) {
        return Err("wrong remote chapter during text verification");
    }
    value.as_bool().ok_or("invalid replacement proof")
}

pub(super) fn confirm(
    page: &mut impl RulatePage,
    scope: &PublicationTarget,
    id: i64,
    html: &str,
) -> Result<()> {
    upload::open(page, scope, id)?;
    if !saved(page, scope, id, html, 5_000)? {
        return Err("replacement not confirmed after reload");
    }
    Ok(())
}

pub(super) fn save(
    page: &mut impl RulatePage,
    scope: &PublicationTarget,
    id: i64,
    html: &str,
) -> Result<()> {
    upload::open(page, scope, id)?;
    if saved(page, scope, id, html, 500)? {
        return Ok(());
    }
    for _ in 0..2 {
        upload::edit(page)?;
        upload::insert(page, html)?;
        // Do not infer success from the old text still being present.
        if saved(page, scope, id, html, 5_000)? {
            return confirm(page, scope, id, html);
        }
        upload::open(page, scope, id)?;
        if saved(page, scope, id, html, 500)? {
            return Ok(());
        }
    }
    Err("replacement text not confirmed")
}
