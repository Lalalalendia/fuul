//! Original CKEditor insertion, two save attempts and strict visible-text proof.
use super::browser::{self as b, Command, Result, RulatePage};
use fuul_storage_core::project_store::publishing::PublicationTarget;
use serde_json::json;

const EDIT: &[&str] = &[
    "div.tools > a.edit[title='Редактировать перевод']",
    "div.tools > a.edit[title*='Редактировать перевод']",
];
const TOGGLE: &[&str] = &["input[name='onEditor']"];
const FRAME: &str = ".cke_wysiwyg_frame";
const SEND: &[&str] = &["#sendTranslate"];

const INSERT: &str = r#"(body, html) => {
    let editable = document.querySelector('.cke_editable');
    if (!editable) editable = body;
    if (!editable) return false;
    editable.innerHTML = html;
    editable.dispatchEvent(new Event('input', { bubbles: true }));
    editable.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
}"#;

// The Python uploader requires a non-placeholder visible fragment >20
// UTF-16 units. Also compare text to the exact approved body, so a failed
// replacement cannot be mistaken for an already present different text.
const SAVED: &str = r#"(html) => {
    const normalize = s => (s || '').replace(/\s+/g,' ').trim();
    const expected = normalize(new DOMParser().parseFromString(html,'text/html').body.textContent);
    if (expected.length <= 20 || expected === 'a') return false;
    return Array.from(document.querySelectorAll('td.t > div > div.text'))
        .some(el => normalize(el.textContent) === expected);
}"#;

pub(super) fn open(page: &mut impl RulatePage, target: &PublicationTarget, id: i64) -> Result<()> {
    let url = format!("{}/{id}", b::book_url(target.book));
    b::navigate(page, &url, "domcontentloaded")?;
    identity(page, target, id)
}

fn identity(page: &mut impl RulatePage, target: &PublicationTarget, id: i64) -> Result<()> {
    if b::chapter_id(&b::current_url(page)?, target.book) != Some(id) {
        return Err("wrong remote chapter page");
    }
    Ok(())
}

fn saved(
    page: &mut impl RulatePage,
    target: &PublicationTarget,
    id: i64,
    html: &str,
    timeout: u64,
) -> Result<bool> {
    let result = b::call(
        page,
        Command::WaitFor {
            script: SAVED,
            argument: json!(html),
            timeout_ms: timeout,
        },
        "remote save verification unavailable",
    )?;
    if !result.is_boolean() {
        return Err("invalid remote save receipt");
    }
    identity(page, target, id)?;
    Ok(result == true)
}

// A retained or recovered ID is not permission to overwrite another body.
// Recognize only the single complete editor-visible fragment, not missing
// DOM, pagination, a paywall or an unrelated text block.
const RETAINED_BODY: &str = r#"(html) => {
    if (document.readyState !== 'complete' || document.querySelector('div.chic-pages')) return false;
    const editor = document.querySelector('div.tools > a.edit[title*="Редактировать перевод"]');
    const blocks = document.querySelectorAll('td.t > div > div.text');
    if (!editor || blocks.length !== 1) return false;
    const normalize = s => (s || '').replace(/\s+/g,' ').trim();
    const actual = normalize(blocks[0].textContent);
    const expected = normalize(new DOMParser().parseFromString(html,'text/html').body.textContent);
    return expected.length > 20 && (actual === expected || actual === '' || actual === 'a');
}"#;

pub(super) fn guard_retained(
    page: &mut impl RulatePage,
    target: &PublicationTarget,
    id: i64,
    html: &str,
) -> Result<()> {
    open(page, target, id)?;
    if b::call(page, Command::AccountId, "retained account unavailable")?.as_i64()
        != Some(target.site_user)
    {
        return Err("retained chapter account differs");
    }
    let safe = b::call(
        page,
        Command::Evaluate {
            script: RETAINED_BODY,
            argument: json!(html),
            frame: None,
        },
        "retained body proof unavailable",
    )?;
    identity(page, target, id)?;
    if safe != true {
        return Err("retained chapter has different or unverified text; inspect manually");
    }
    Ok(())
}

pub(super) fn edit(page: &mut impl RulatePage) -> Result<()> {
    b::click(page, EDIT, true)?;
    if b::visible(page, TOGGLE)? {
        b::click(page, TOGGLE, true)?;
        b::click(page, EDIT, true)?;
    }
    b::wait(page, FRAME, "visible")
}

pub(super) fn insert(page: &mut impl RulatePage, html: &str) -> Result<()> {
    if b::call(
        page,
        Command::Evaluate {
            script: INSERT,
            argument: json!(html),
            frame: Some(FRAME),
        },
        "CKEditor insertion failed",
    )? != true
    {
        return Err("CKEditor body not found");
    }
    b::click(page, SEND, true)
}

/// An already verified body (e.g. after a crash before local commit)
/// is settled without another remote write.
pub(super) fn save(
    page: &mut impl RulatePage,
    target: &PublicationTarget,
    id: i64,
    html: &str,
) -> Result<()> {
    open(page, target, id)?;
    if saved(page, target, id, html, 500)? {
        return Ok(());
    }
    for _ in 0..2 {
        edit(page)?;
        insert(page, html)?;
        if saved(page, target, id, html, 5_000)? {
            return Ok(());
        }
        open(page, target, id)?;
    }
    Err("remote text was not confirmed")
}
