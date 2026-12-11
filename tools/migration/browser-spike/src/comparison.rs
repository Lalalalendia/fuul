//! Differential capability observations on a local fixture; not a production parser.
use super::Result;
use playwright_rs::protocol::BrowserContextOptions;
use playwright_rs::{Error, GotoOptions, Page, Playwright, WaitUntil};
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
