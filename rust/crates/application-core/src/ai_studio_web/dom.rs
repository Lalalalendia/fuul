//! AI Studio's ordinary rendered editor; no private API or automation hiding.
use crate::browser_runtime::WebDriver;
use serde_json::{json, Value};

type Result<T> = std::result::Result<T, String>;

const SNAPSHOT: &str = r#"
const visible = e => !!e && !!e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
const buttons = Array.from(document.querySelectorAll('button')).filter(visible);
const label = e => [e.getAttribute('aria-label'),e.getAttribute('title'),e.innerText].map(s=>(s||'').trim());
const run = buttons.filter(e=>label(e).some(s=>/^(run|запустить)(?:\s*\(.*\))?$/i.test(s)));
const stop = buttons.some(e=>label(e).some(s=>/^(stop|stop generating|stop response|остановить|остановить генерацию)$/i.test(s)));
const models = Array.from(document.querySelectorAll('div.chat-turn-container.model'));
const users = document.querySelectorAll('div.chat-turn-container.user');
const turn = models.length ? models[models.length-1] : null;
const blocks = turn ? Array.from(turn.querySelectorAll('div.markdown,div.model-response')).filter(visible) : [];
const answer = blocks.filter(e=>!e.closest('ms-thought-chunk,.thought,.thinking,.thought-container,[data-thought]') &&
    !blocks.some(other=>other!==e && other.contains(e)));
const text = answer.map(e=>(e.innerText||'').trim()).filter(Boolean).join('\n\n');
const modelCards=Array.from(document.querySelectorAll('.model-selector-card')).filter(visible);
return {
    url: location.href,
    model: modelCards.length===1 ? (modelCards[0].innerText||'').trim() : '',
    users:users.length,models:models.length,text,
    running:stop,
    run_present:run.length===1,
    run_ready:run.length===1 && !run[0].disabled && run[0].getAttribute('aria-disabled')!=='true',
    completion:!!turn && (Array.from(document.querySelectorAll('.chat-hallucinations-disclaimer')).some(visible) ||
        Array.from(turn.querySelectorAll('button')).filter(visible).some(e=>label(e).some(s=>/^(copy|copy text|копировать)$/i.test(s)))),
    blocked:!!turn && /(^|\n)\s*Content blocked\s*(\n|$)/i.test(turn.innerText||''),
    error:Array.from(document.querySelectorAll('.model-error,[role="alert"]')).filter(visible)
        .some(e=>!!(e.innerText||'').trim()),
    alternatives:Array.from(document.querySelectorAll('.inline-preference-option-content')).some(visible)
};
"#;

const CONTROL: &str = r#"
const visible=e=>!!e && !!e.getClientRects().length && getComputedStyle(e).visibility!=='hidden';
const nodes=s=>Array.from(document.querySelectorAll(s)).filter(visible);
const only=a=>a.length===1?a[0]:null;
const label=e=>[e.getAttribute('aria-label'),e.getAttribute('title'),e.innerText].map(s=>(s||'').trim());
if (location.origin!=='https://aistudio.google.com') return null;
switch(arguments[0]) {
case 'prompt':
    return only(nodes('textarea').filter(e=>!e.disabled && !e.readOnly &&
        !/instructions|инструкц/i.test(e.placeholder||'') &&
        !/instructions|инструкц/i.test(e.getAttribute('aria-label')||'')));
case 'run':
    return only(nodes('button').filter(e=>!e.disabled && e.getAttribute('aria-disabled')!=='true' &&
        label(e).some(s=>/^(run|запустить)(?:\s*\(.*\))?$/i.test(s))));
case 'model_card':
    return only(nodes('.model-selector-card'));
case 'model_option':
    return only(nodes('button,[role="button"],[role="option"],[id^="model-carousel-row-models/"]')
        .filter(e=>(e.id==='model-carousel-row-models/'+arguments[1] ||
        label(e).some(s=>s===arguments[1])) && !e.disabled));
case 'instructions':
    return only(nodes('button').filter(e=>label(e).some(s=>/^(system instructions|системные инструкции)$/i.test(s))));
case 'instruction_field':
    return only(nodes('textarea').filter(e=>!e.disabled && !e.readOnly &&
        /instructions|инструкц/i.test((e.placeholder||'')+' '+(e.getAttribute('aria-label')||''))));
case 'close_instructions':
    return only(nodes('button').filter(e=>label(e).some(s=>/^(close panel|закрыть панель)$/i.test(s))));
default:return null;
}
"#;

pub(super) fn snapshot(page: &WebDriver) -> Result<super::state::Snapshot> {
    serde_json::from_value(page.script(SNAPSHOT, vec![])?)
        .map_err(|_| "AI Studio editor observation unavailable".into())
}

pub(super) fn control(page: &WebDriver, name: &str, value: &str) -> Result<Value> {
    let result = page.script(CONTROL, vec![json!(name), json!(value)])?;
    if result.is_null() {
        return Err(format!("AI Studio control not uniquely identified: {name}"));
    }
    Ok(result)
}

pub(super) fn check_value(page: &WebDriver, element: &Value, value: &str) -> Result<()> {
    let observed = page.script("return arguments[0].value;", vec![element.clone()])?;
    if observed.as_str() != Some(value) {
        return Err("AI Studio input did not retain the reviewed value".into());
    }
    Ok(())
}
