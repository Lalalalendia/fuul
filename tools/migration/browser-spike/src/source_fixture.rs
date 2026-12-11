//! Read-only synthetic chapter layouts for the three source families.
//! No external URLs, challenge-solving logic, or network fallback.
use super::Result;
use playwright_rs::{GotoOptions, Page, WaitForOptions, WaitForState, WaitUntil};
use serde_json::{Value, json};

pub(super) async fn collect(page: &Page, origin: &str, request: &Value) -> Result<Value> {
    let site = request["site"].as_str().ok_or("missing source layout")?;
    let selector = match site {
        "69shuba" => ".txtnav",
        "101kanshu" | "101kks" => "#txtcontent",
        _ => return Err("unknown source fixture layout".into()),
    };
    let chapter = request["chapter"].as_u64().filter(|n| (1..=9).contains(n))
        .ok_or("unknown source fixture chapter")?;
    let url = format!("{origin}/source/{site}/{chapter}");
    let response = page.goto(&url, Some(GotoOptions::new().wait_until(WaitUntil::DomContentLoaded)))
        .await?.ok_or("missing source response")?;
    let status = response.status();
    if status != 200 {
        return Ok(unavailable(status as u64, "denied"));
    }
    if page.url() != url {
        return Ok(unavailable(200, "wrong_page"));
    }
    if page.title().await? == "Access verification required" {
        return Ok(unavailable(200, "verification"));
    }
    // A fixed synthetic fixture may render its content shortly after DOM load.
    // Wait only for this known local selector, never attempt to clear a check.
    let content = page.locator(selector);
    if chapter == 7 {
        content.first().wait_for(Some(WaitForOptions::builder()
            .state(WaitForState::Visible).timeout(1500.0).build())).await?;
    }
    let count = content.count().await?;
    if count == 0 {
        return Ok(unavailable(200, "empty"));
    }
    if count != 1 {
        return Ok(unavailable(200, "ambiguous"));
    }
    if !content.is_visible().await? {
        return Ok(unavailable(200, "empty"));
    }
    let text = content.inner_text().await?;
    // Reconfirm the page after the read so an intervening navigation cannot
    // attach another page's content to this chapter identity.
    if page.url() != url {
        return Ok(unavailable(200, "wrong_page"));
    }
    if page.title().await? == "Access verification required" {
        return Ok(unavailable(200, "verification"));
    }
    if text.trim().is_empty() {
        return Ok(unavailable(200, "empty"));
    }
    Ok(json!({"status":200,"outcome":"ready","text":text}))
}

fn unavailable(status: u64, reason: &str) -> Value {
    json!({"status":status,"outcome":reason,"text":null})
}
