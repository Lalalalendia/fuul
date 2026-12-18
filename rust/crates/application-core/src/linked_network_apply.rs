//! Single add-only submission with conservative read-back. No deletion or retry.
use crate::{
    browser_runtime::WebDriver,
    linked_network_browser::{connected_url, exact_editor, inspect, read, Result, DOM},
};
use reqwest::Url;
use serde_json::{json, Value};

const SELECT: &str = r#"
const expected = new URL(arguments[0]);
const actual = new URL(location.href);
const same = u => u.origin === expected.origin && !u.username && !u.password &&
    u.pathname.replace(/\/+$/,'') === expected.pathname && !u.search && !u.hash;
if (!same(actual)) return null;
const forms = document.querySelectorAll('form#form-edit');
if (forms.length !== 1) return null;
const form = forms[0];
if (form.method.toLowerCase() !== 'post' || !same(new URL(form.action, location.href))) return null;
const fields = form.querySelectorAll('input[name="BookConnected[connected_id]"]');
const selects = form.querySelectorAll('select');
const buttons = form.querySelectorAll('button[type="submit"],input[type="submit"]');
if (fields.length !== 1 || selects.length !== 1 || buttons.length !== 1) return null;
const field = fields[0], select = selects[0], button = buttons[0];
if (field.disabled || field.readOnly || select.disabled || button.disabled ||
    button.hasAttribute('formaction') || button.hasAttribute('formmethod') ||
    button.hasAttribute('formtarget') || (form.target && form.target !== '_self')) return null;
const choices = Array.from(select.options).filter(option =>
    !option.disabled && /текущ|current site/i.test(option.textContent || ''));
if (choices.length !== 1 ||
    Array.from(select.options).filter(o=>o.value===choices[0].value).length !== 1) return null;
if (arguments[1] === 'prepare') {
    select.value = choices[0].value;
    select.dispatchEvent(new Event('input',{bubbles:true}));
    select.dispatchEvent(new Event('change',{bubbles:true}));
    return field;
}
if (select.value !== choices[0].value || field.value.trim() !== arguments[2]) return null;
return button;
"#;

fn expected_after(before: &[i64], source: i64, target: i64) -> Result<Vec<i64>> {
    if source <= 0
        || target <= 0
        || source == target
        || before.contains(&target)
        || before.len() >= 8
    {
        return Err("invalid or full related-book editor".into());
    }
    let mut after = before.to_vec();
    after.push(target);
    after.sort_unstable();
    Ok(after)
}

fn check_before(actual: &[i64], expected: &[i64]) -> Result<()> {
    if actual != expected {
        return Err("related-book rows changed; scan again before writing".into());
    }
    Ok(())
}

fn check_current(
    page: &WebDriver,
    site: &str,
    account: i64,
    source: i64,
    before: &[i64],
) -> Result<()> {
    let current = inspect(site, account, source, &page.script(DOM, vec![])?)?;
    check_before(&current, before)
}

fn prepare_button(
    page: &WebDriver,
    site: &str,
    account: i64,
    source: i64,
    target: i64,
    before: &[i64],
    stop: &dyn Fn() -> bool,
) -> Result<Value> {
    let expected = connected_url(site, source)?;
    if stop() {
        return Err("network application cancelled".into());
    }
    check_current(page, site, account, source, before)?;
    let field = page.script(
        SELECT,
        vec![json!(expected.as_str()), json!("prepare"), Value::Null],
    )?;
    if field.is_null() || stop() {
        return Err("related-book form or current-site option not confirmed".into());
    }
    page.fill(&field, &target.to_string())?;
    check_current(page, site, account, source, before)?;
    let button = page.script(
        SELECT,
        vec![
            json!(expected.as_str()),
            json!("submit"),
            json!(target.to_string()),
        ],
    )?;
    let actual = Url::parse(&page.url()?).map_err(|_| "invalid browser URL")?;
    if button.is_null() || stop() || !exact_editor(&actual, &expected) {
        return Err("related-book submission not admitted".into());
    }
    Ok(button)
}

pub fn add_checked(
    page: &WebDriver,
    site: &str,
    account: i64,
    source: i64,
    target: i64,
    before: &[i64],
    stop: &dyn Fn() -> bool,
) -> Result<Vec<i64>> {
    let wanted = expected_after(before, source, target)?;
    let button = prepare_button(page, site, account, source, target, before, stop)?;
    // A failed WebDriver response may still mean that the server committed.
    // Always reconcile by reading, never retry the click.
    let _submitted = page.click(&button);
    let after = read(page, site, account, source, &|| false)
        .map_err(|_| "submission outcome unknown; scan again, do not repeat blindly")?;
    if after != wanted {
        return Err("submission not confirmed exactly; scan again, no retry".into());
    }
    Ok(after)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_physical_rows_and_capacity_are_preserved() {
        let before = vec![-10, 20, 20];
        assert_eq!(
            expected_after(&before, 10, 30).unwrap(),
            vec![-10, 20, 20, 30]
        );
        assert!(expected_after(&before, 10, 20).is_err());
        assert!(expected_after(&before, 10, 10).is_err());
        assert!(expected_after(&before, 10, -30).is_err());
        assert!(expected_after(&[20; 8], 10, 30).is_err());
        assert!(check_before(&[-10, 20], &before).is_err());
        assert!(check_before(&before, &before).is_ok());
    }
}
