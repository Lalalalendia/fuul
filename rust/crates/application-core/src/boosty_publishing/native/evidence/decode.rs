//! Pure decoding of independently observed DOM evidence.
use super::super::schedule::parse_schedule_summary;
use crate::boosty_publishing::page::{BrowserResult, FormIdentity, Receipt};
use fuul_source_core::boosty::canonical_url;
use serde_json::Value;

fn owner_slug(url: &str) -> BrowserResult<&str> {
    let slug = url
        .strip_prefix("https://boosty.to/")
        .ok_or("invalid Boosty owner link origin")?
        .trim_end_matches('/');
    if slug.is_empty()
        || !slug
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
    {
        return Err("invalid Boosty owner link".into());
    }
    Ok(slug)
}

pub(super) fn identity(value: &Value, creator: &str) -> BrowserResult<FormIdentity> {
    let url = value["url"].as_str().ok_or("missing Boosty form URL")?;
    let owner = owner_slug(
        value["owner"]
            .as_str()
            .ok_or("missing signed-in creator link")?,
    )?;
    let expected = format!("https://boosty.to/{creator}/new-post");
    if url.trim_end_matches('/') != expected || !owner.eq_ignore_ascii_case(creator) {
        return Err("Boosty authenticated creator mismatch".into());
    }
    Ok(FormIdentity {
        url: url.to_owned(),
        creator: owner.to_owned(),
        authenticated: true,
    })
}

pub(super) fn receipt(
    value: &Value,
    expected_url: &str,
    creator: &str,
) -> BrowserResult<Option<Receipt>> {
    if value["alert"] != false {
        return Err("Boosty receipt alert or invalid observation".into());
    }
    let url = canonical_url(value["url"].as_str().ok_or("missing receipt URL")?, creator)
        .map_err(|_| "invalid Boosty receipt URL")?;
    if url != expected_url {
        return Err("Boosty receipt navigation changed".into());
    }
    let (Some(title), Some(schedule)) = (value["title"].as_str(), value["schedule"].as_str())
    else {
        return Ok(None);
    };
    if title.trim().is_empty() || schedule.trim().is_empty() {
        return Ok(None);
    }
    let date = parse_schedule_summary(schedule)?.ok_or("Boosty receipt is not scheduled")?;
    Ok(Some(Receipt {
        url,
        title: title.trim().to_owned(),
        scheduled_at: Some(date),
    }))
}
