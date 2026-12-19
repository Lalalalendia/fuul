//! Native AI Studio Web translation candidate; one click, no hidden retries.
mod dom;
mod profile;
mod state;

pub use profile::launch;

use crate::browser_runtime::WebDriver;
use reqwest::Url;
use std::{
    thread,
    time::{Duration, Instant},
};

type Result<T> = std::result::Result<T, String>;

const NEW_CHAT: &str = "https://aistudio.google.com/app/prompts/new_chat";

fn editor_origin(value: &str) -> bool {
    Url::parse(value).is_ok_and(|url| {
        url.scheme() == "https"
            && url.host_str() == Some("aistudio.google.com")
            && url.port().is_none()
            && url.username().is_empty()
            && url.password().is_none()
            && url.path().starts_with("/app/")
    })
}

fn check_stop(stop: &dyn Fn() -> bool) -> Result<()> {
    if stop() {
        return Err("AI Studio stopped".into());
    }
    Ok(())
}

fn observe(page: &WebDriver) -> Result<state::Snapshot> {
    let value = dom::snapshot(page)?;
    if !editor_origin(&value.url) {
        return Err("AI Studio editor origin not confirmed".into());
    }
    value.healthy()?;
    Ok(value)
}

fn model_matches(observed: &str, expected: &str) -> bool {
    observed.lines().any(|line| line.trim() == expected)
}

fn wait_login(page: &WebDriver, stop: &dyn Fn() -> bool) -> Result<()> {
    let started = Instant::now();
    while started.elapsed() < Duration::from_secs(600) {
        check_stop(stop)?;
        if editor_origin(&page.url()?) {
            if let Ok(value) = observe(page) {
                if value.clean_chat() && dom::control(page, "prompt", "").is_ok() {
                    return Ok(());
                }
            }
        }
        thread::sleep(Duration::from_millis(500));
    }
    Err("AI Studio login or new chat not confirmed".into())
}

fn choose_model(page: &WebDriver, model: &str, stop: &dyn Fn() -> bool) -> Result<()> {
    check_stop(stop)?;
    if model_matches(&observe(page)?.model, model) {
        return Ok(());
    }
    let card = dom::control(page, "model_card", "")?;
    page.click(&card)?;
    thread::sleep(Duration::from_millis(600));
    check_stop(stop)?;
    let option = dom::control(page, "model_option", model)?;
    page.click(&option)?;
    thread::sleep(Duration::from_millis(600));
    if !model_matches(&observe(page)?.model, model) {
        return Err("selected AI Studio model not confirmed".into());
    }
    Ok(())
}

fn instructions(page: &WebDriver, text: &str, stop: &dyn Fn() -> bool) -> Result<()> {
    if text.is_empty() {
        return Ok(());
    }
    check_stop(stop)?;
    page.click(&dom::control(page, "instructions", "")?)?;
    thread::sleep(Duration::from_millis(400));
    let field = dom::control(page, "instruction_field", "")?;
    page.fill(&field, text)?;
    dom::check_value(page, &field, text)?;
    check_stop(stop)?;
    page.click(&dom::control(page, "close_instructions", "")?)?;
    Ok(())
}

/// Prepare a fresh chat. Login is manual in the visible saved profile.
pub fn prepare(
    page: &WebDriver,
    model: &str,
    instruction: &str,
    stop: &dyn Fn() -> bool,
) -> Result<()> {
    if model.trim().is_empty() || model.len() > 128 || instruction.len() > 100_000 {
        return Err("invalid AI Studio settings".into());
    }
    check_stop(stop)?;
    page.navigate(NEW_CHAT, 60_000)?;
    wait_login(page, stop)?;
    choose_model(page, model, stop)?;
    instructions(page, instruction, stop)?;
    let value = observe(page)?;
    if !value.clean_chat() || !model_matches(&value.model, model) {
        return Err("AI Studio chat or model changed before submission".into());
    }
    Ok(())
}

/// Persist the caller's intent immediately before the single Run click.
/// On timeout, block or uncertain response, never return partial text as success.
pub fn send_once(
    page: &WebDriver,
    model: &str,
    prompt: &str,
    timeout: Duration,
    stop: &dyn Fn() -> bool,
    before_submit: impl FnOnce() -> Result<()>,
) -> Result<String> {
    if prompt.trim().is_empty()
        || prompt.len() > 300_000
        || !(60..=1800).contains(&timeout.as_secs())
    {
        return Err("invalid AI Studio prompt or timeout".into());
    }
    check_stop(stop)?;
    let baseline = observe(page)?;
    if !baseline.clean_chat() || !model_matches(&baseline.model, model) {
        return Err("AI Studio fresh chat required".into());
    }
    let field = dom::control(page, "prompt", "")?;
    page.fill(&field, prompt)?;
    dom::check_value(page, &field, prompt)?;
    let current = observe(page)?;
    if !current.clean_chat() || !current.run_ready || !model_matches(&current.model, model) {
        return Err("AI Studio editor changed during preparation".into());
    }
    let button = dom::control(page, "run", "")?;
    check_stop(stop)?;
    before_submit()?;
    // The click may reach the server even when the response is lost.
    // Read back; never click again automatically.
    let _submitted = page.click(&button);
    wait_answer(page, model, timeout, stop)
}

fn wait_answer(
    page: &WebDriver,
    model: &str,
    timeout: Duration,
    stop: &dyn Fn() -> bool,
) -> Result<String> {
    let started = Instant::now();
    let mut completion = state::Completion::default();
    while started.elapsed() < timeout {
        check_stop(stop)?;
        let value = observe(page)?;
        if !model_matches(&value.model, model) {
            return Err("AI Studio model changed during generation".into());
        }
        if let Some(text) = completion.observe(&value, started.elapsed())? {
            return Ok(text);
        }
        thread::sleep(Duration::from_millis(500));
    }
    Err("AI Studio completion unconfirmed; review retained intent, do not resend".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_exact_provider_origin_and_model_are_accepted() {
        assert!(editor_origin(NEW_CHAT));
        for value in [
            "https://accounts.google.com/",
            "https://aistudio.google.com.evil.test/app/",
            "http://aistudio.google.com/app/",
            "https://aistudio.google.com:444/app/",
            "https://user@aistudio.google.com/app/",
        ] {
            assert!(!editor_origin(value));
        }
        assert!(model_matches("Gemini 3 Pro\nPreview", "Gemini 3 Pro"));
        assert!(!model_matches("Gemini 3 Pro Preview", "Gemini 3 Pro"));
    }
}
