//! Differential capability observations on a local fixture; not a production parser.
use super::Result;
use playwright_rs::protocol::BrowserContextOptions;
use playwright_rs::{Error, GotoOptions, Page, Playwright, WaitForOptions, WaitForState, WaitUntil};
use std::time::Duration;
use tempfile::tempdir;

const CASES: &[&str] = &[
    "/ready", "/delayed", "/empty", "/denied", "/verification",
    "/rate-limit", "/unavailable", "/redirect", "/denied-redirect",
];

fn observation(name: &str, value: &str) {
    println!("OBS\t{name}\t{value}");
}

async fn inspect(page: &Page, origin: &str, path: &str) -> Result<String> {
    let response = page.goto(
        &format!("{origin}{path}"),
        Some(GotoOptions::new().wait_until(WaitUntil::DomContentLoaded)),
    ).await?.ok_or("missing navigation response")?;
    let status = response.status();
    let final_path = page.url().strip_prefix(origin).ok_or("unexpected origin")?.to_owned();
    let outcome = if status != 200 {
        "denied".to_owned()
    } else if page.title().await? == "Access verification required" {
        "verification".to_owned()
    } else if final_path == "/empty" {
        assert_eq!(page.locator("#chapter").count().await?, 0);
        "empty".to_owned()
    } else {
        format!("ready:{}", page.locator("#chapter").inner_text().await?)
    };
    Ok(format!("{status}|{final_path}|{outcome}"))
}

// Exercise the form actions used by the Rulate and Boosty ports on a disposable
// local page. No actual publication, external navigation, or account interaction.
async fn form_observations(page: &Page, origin: &str) -> Result<()> {
    page.goto(&format!("{origin}/form"), Some(GotoOptions::new().wait_until(WaitUntil::DomContentLoaded))).await?;
    let title = page.locator("#title");
    title.fill("Local \u{4e66}\u{1f642}", None).await?;
    observation("form_title", &title.input_value(None).await?);

    let checked = page.locator("#paid");
    checked.check(None).await?;
    observation("form_checked", if checked.is_checked().await? { "yes" } else { "no" });
    checked.uncheck(None).await?;
    observation("form_unchecked", if checked.is_checked().await? { "no" } else { "yes" });

    let selection = page.locator("#level");
    let values = selection.select_option("member", None).await?;
    assert_eq!(values, vec!["member".to_owned()]);
    observation("form_select", &selection.input_value(None).await?);

    let editor = page.locator("#editable");
    editor.click(None).await?;
    page.keyboard().insert_text("Text \u{4e66}\u{1f642}").await?;
    observation("form_editor", &editor.inner_text().await?);

    let frame_input = page.frame_locator("#editor").locator("#frame-input");
    frame_input.fill("Frame draft", None).await?;
    observation("frame_fill", &frame_input.input_value(None).await?);

    page.locator("#prepare").click(None).await?;
    let receipt = page.locator("#receipt");
    receipt.wait_for(Some(WaitForOptions::builder().state(WaitForState::Visible).timeout(5000.0).build())).await?;
    observation("form_receipt", &receipt.inner_text().await?);

    // Known 0.22.0 gap: Locator::evaluate does not auto-wait as Python does.
    // Wait explicitly before evaluate; test the supported composition, not the
    // unmodified upstream API.
    let late = page.locator("#late-value");
    late.wait_for(Some(WaitForOptions::builder().state(WaitForState::Attached).timeout(5000.0).build())).await?;
    let value: String = late.evaluate("(element) => element.textContent", ()).await?;
    observation("locator_evaluate_after_wait", &value);

    match page.locator("#absent").wait_for(Some(WaitForOptions::builder().state(WaitForState::Visible).timeout(250.0).build())).await {
        Err(Error::Timeout(_)) => observation("missing_control", "timeout"),
        Err(e) => return Err(format!("unexpected missing-control error: {e}").into()),
        Ok(_) => return Err("missing control was accepted".into()),
    }
    let count: i32 = page.evaluate("() => window.localPrepareCount", ()).await?;
    observation("form_action_count", &count.to_string());
    Ok(())
}

pub(super) async fn run(origin: &str) -> Result<()> {
    let port = origin.strip_prefix("http://127.0.0.1:")
        .ok_or("fixture must be loopback")?.parse::<u16>()?;
    if port == 0 || origin != format!("http://127.0.0.1:{port}") {
        return Err("invalid loopback origin".into());
    }
    let pw = Playwright::launch().await?;
    let profile = tempdir()?;
    let path = profile.path().to_str().ok_or("non-UTF-8 profile")?;
    let options = BrowserContextOptions::builder()
        .channel("chrome".to_owned()).headless(true).chromium_sandbox(true).build();
    let context = pw.chromium().launch_persistent_context_with_options(path, options).await?;
    let result: Result<()> = async {
        let page = context.new_page().await?;
        let version: String = page.evaluate("() => navigator.userAgent", ()).await?;
        observation("user_agent", &version);
        for case in CASES {
            observation(case, &inspect(&page, origin, case).await?);
        }
        inspect(&page, origin, "/ready").await?;
        observation("frame", &page.frame_locator("#editor").locator("#text").inner_text().await?);
        let value: String = page.evaluate("(value) => value", "Unicode \u{4e66}\u{1f642}").await?;
        observation("evaluate", &value);
        form_observations(&page, origin).await?;
        let slow_page = context.new_page().await?;
        let timed = slow_page.goto(
            &format!("{origin}/slow"),
            Some(GotoOptions::new().timeout(Duration::from_millis(250))),
        ).await;
        match timed {
            Err(Error::Timeout(_)) | Err(Error::NavigationTimeout { .. }) => observation("timeout", "timeout"),
            Err(e) => return Err(format!("unexpected navigation error: {e}").into()),
            Ok(_) => return Err("slow fixture did not time out".into()),
        }
        slow_page.close().await?;
        observation("closed", if slow_page.is_closed() { "yes" } else { "no" });
        Ok(())
    }.await;
    context.close().await?;
    result
}
