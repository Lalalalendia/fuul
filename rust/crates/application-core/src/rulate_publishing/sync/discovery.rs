//! Read the original link and alternate titles; never submit the edit form.
use super::access::{authorized, evaluate};
use crate::rulate_publishing::{
    browser::{self as b, RulatePage},
    runner::PublishClock,
};
use fuul_storage_core::{
    project_store::{publishing::sync::SyncScope, ProjectStore},
    Result,
};
use serde_json::Value;

const READ: &str = r#"() => {
    const field = document.querySelector('#Book_source_url') ||
                  document.querySelector("input[name='Book[source_url]']");
    if (!field || typeof field.value !== 'string') return null;
    const titles = Array.from(document.querySelectorAll(
        "input[id^='Book_a_title_'],input[name^='Book[a_title_']"
    )).map(input => input.value || '');
    return {url:field.value,titles};
}"#;

pub fn discover_source(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    scope: &SyncScope,
) -> Result<Value> {
    let url = format!("https://tl.rulate.ru/book/{}/edit/info", scope.book);
    if clock.stopped() {
        return Err("source discovery stopped".into());
    }
    authorized(page, scope, &url)?;
    if !clock.wait(1.0) || clock.stopped() {
        return Err("source discovery stopped".into());
    }
    let first = evaluate(page, READ, Value::Null)?;
    if !clock.wait(0.35) || clock.stopped() {
        return Err("source discovery stopped".into());
    }
    let second = evaluate(page, READ, Value::Null)?;
    if first != second || !second.is_object() || b::bare_url(&b::current_url(page)?) != url {
        return Err("source field unavailable or changed".into());
    }
    store.record_rulate_source(scope, &second)
}
