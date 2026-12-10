//! Original add/plus/save/arrow and CKEditor Source flow, with single-shot guards.
use super::dom::{self, Target};
use crate::rulate_publishing::browser::{self as b, Command, Result, RulatePage};
use serde_json::{json, Value};

const EXACT_CLICK: &str = r#"(args)=>{
    const candidates=Array.from(document.querySelectorAll(args.selector)).filter(e=>
        e.getClientRects().length && getComputedStyle(e).visibility!=='hidden' && getComputedStyle(e).display!=='none' &&
        (args.text===null || (e.textContent||'').trim()===args.text));
    if(candidates.length!==1)return false;
    candidates[0].scrollIntoView({block:'center'});candidates[0].click();return true;
}"#;
fn click(page: &mut impl RulatePage, selector: &str, text: Option<&str>) -> Result<()> {
    let value = b::call(
        page,
        Command::Evaluate {
            script: EXACT_CLICK,
            argument: json!({"selector":selector,"text":text}),
            frame: None,
        },
        "unique editor control unavailable",
    )?;
    if value != true {
        return Err("ambiguous editor control");
    }
    Ok(())
}

const COUNT: &str = r#"(before)=>{
    const root=document.querySelector('#Tr');
    if(!root)return false;
    const rows=Array.from(root.querySelectorAll('tr')).filter(row=>
        Array.from(row.querySelectorAll('div.text,div.tools,td.c,td.o')).some(el=>el.closest('tr')===row));
    return rows.length===before+1 && !!rows[rows.length-1].querySelector('a:has(i.icon-arrow-right),a:has(.icon-arrow-right)');
}"#;

fn await_true(
    page: &mut impl RulatePage,
    script: &'static str,
    argument: Value,
    timeout_ms: u64,
) -> Result<()> {
    if b::call(
        page,
        Command::WaitFor {
            script,
            argument,
            timeout_ms,
        },
        "editor wait failed",
    )? != true
    {
        return Err("editor state not confirmed");
    }
    Ok(())
}

fn append(page: &mut impl RulatePage, before: &[Value], index: usize) -> Result<()> {
    dom::click_row(page, before, index, "a.add[title*='Добавить фрагмент']")?;
    b::wait(page, "a.xp", "visible")?;
    click(page, "a.xp", Some(""))?;
    b::wait(page, "button", "visible")?;
    click(page, "button", Some("Сохранить"))?;
    await_true(page, COUNT, json!(before.len()), 20_000)?;
    let now = dom::observe(page)?;
    if now.len() != before.len() + 1
        || before.iter().zip(&now).any(|(a, b)| a["html"] != b["html"])
        || !now
            .last()
            .is_some_and(|r| r["html"].is_null() && r["arrow"] == 1)
    {
        return Err("new separate fragment not positively identified");
    }
    dom::click_row(
        page,
        &now,
        before.len(),
        "a:has(i.icon-arrow-right),a:has(.icon-arrow-right)",
    )
}

pub(super) fn ready(page: &mut impl RulatePage) -> Result<()> {
    // Do not change global editor mode during an advertisement mutation.
    if !b::visible(page, &["input[name='offEditor']"])? {
        return Err("enable CKEditor before advertisement maintenance");
    }
    Ok(())
}

pub(super) fn edit(page: &mut impl RulatePage, before: &[Value], target: Target) -> Result<()> {
    match target {
        Target::Existing(i) => {
            dom::click_row(page, before, i, "a.edit[title*='Редактировать перевод']")
        }
        Target::Append(i) => append(page, before, i),
    }
}

const SOURCE: &str =
    "a.cke_button__source,button.cke_button__source,[aria-label='Источник'],[aria-label='Source']";
const FILL: &str = r#"(html)=>{
    const visible=e=>e.getClientRects().length && getComputedStyle(e).visibility!=='hidden';
    const rows=Array.from(document.querySelectorAll('textarea.cke_source')).filter(visible);
    if(rows.length!==1)return false;
    const field=rows[0];field.value=html;
    field.dispatchEvent(new Event('input',{bubbles:true}));
    field.dispatchEvent(new Event('change',{bubbles:true}));
    return field.value===html;
}"#;
const CLOSED: &str = r#"()=>!Array.from(document.querySelectorAll('textarea.cke_source,#sendTranslate'))
    .some(e=>e.getClientRects().length && getComputedStyle(e).visibility!=='hidden')"#;

pub(super) fn save(page: &mut impl RulatePage, html: &str) -> Result<()> {
    if !b::visible(page, &["textarea.cke_source"])? {
        b::wait(page, SOURCE, "visible")?;
        click(page, SOURCE, None)?;
    }
    b::wait(page, "textarea.cke_source", "visible")?;
    let filled = b::call(
        page,
        Command::Evaluate {
            script: FILL,
            argument: json!(html),
            frame: None,
        },
        "source textarea fill failed",
    )?;
    if filled != true {
        return Err("ambiguous source textarea");
    }
    b::wait(page, "#sendTranslate", "visible")?;
    click(page, "#sendTranslate", None)?;
    await_true(page, CLOSED, Value::Null, 20_000)
}
