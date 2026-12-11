//! Fail closed before any remote submission.
use super::page::{
    trace_step, Access, BoostyPage, BoostyStage, BrowserResult, Control, FormIdentity, FormSnapshot,
};
use chrono::{NaiveDateTime, TimeDelta};
use fuul_source_core::boosty::{editor_lines_match, fit_title, normalized_lines, tag};
use serde_json::Value;

pub(super) struct Post<'a> {
    pub id: Option<i64>,
    pub creator: &'a str,
    pub title: &'a str,
    pub lines: Vec<String>,
    pub access: Access,
    pub level: Option<&'a str>,
    pub date: NaiveDateTime,
}

pub(super) fn post_id(row: &Value) -> Option<i64> {
    row["id"].as_i64().filter(|id| *id > 0)
}

pub(super) fn parse_post<'a>(
    control: &dyn Control,
    creator: &'a str,
    row: &'a Value,
) -> BrowserResult<Post<'a>> {
    trace_step(control, post_id(row), BoostyStage::Payload, || {
        Post::from_row(creator, row)
    })
}

fn field<'a>(row: &'a Value, key: &str) -> BrowserResult<&'a str> {
    row[key]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or_else(|| format!("missing Boosty {key}"))
}

fn access(row: &Value) -> BrowserResult<(Access, Option<&str>)> {
    let mode = Access::from_storage(row["access_mode"].as_str().unwrap_or(""))?;
    let level_id = row["subscription_level_id"].as_i64();
    if !row["subscription_level_id"].is_null() && level_id.is_none() {
        return Err("invalid Boosty subscription level ID".into());
    }
    mode.validate_automatic(level_id)?;
    let level = if mode.requires_subscription() {
        Some(field(row, "subscription_level_name")?)
    } else {
        None
    };
    Ok((mode, level))
}

impl<'a> Post<'a> {
    pub(super) fn from_row(creator: &'a str, row: &'a Value) -> BrowserResult<Self> {
        if creator.is_empty()
            || !creator
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        {
            return Err("invalid Boosty creator".into());
        }
        let title = field(row, "title")?.trim();
        let body = field(row, "body_text")?;
        let size = body.chars().count();
        let lines = normalized_lines(body);
        if lines.is_empty() || size > 90_000 || row["char_count"].as_u64() != Some(size as u64) {
            return Err("invalid Boosty body or character count".into());
        }
        let (access, level) = access(row)?;
        let date = NaiveDateTime::parse_from_str(field(row, "scheduled_at")?, "%Y-%m-%dT%H:%M")
            .map_err(|_| "invalid Boosty local schedule")?;
        Ok(Self {
            id: post_id(row),
            creator,
            title,
            lines,
            access,
            level,
            date,
        })
    }

    pub(super) fn check_date(&self, control: &dyn Control) -> BrowserResult<()> {
        let minimum = control
            .local_now()
            .checked_add_signed(TimeDelta::minutes(1))
            .ok_or("Boosty local clock overflow")?;
        if self.date <= minimum {
            return Err(
                "Boosty schedule is too close or expired; never publish immediately".into(),
            );
        }
        Ok(())
    }
}

fn identity(value: &FormIdentity, creator: &str) -> BrowserResult<()> {
    let expected = format!("https://boosty.to/{creator}/new-post");
    if !value.authenticated
        || !value.creator.eq_ignore_ascii_case(creator)
        || value.url.trim_end_matches('/') != expected
    {
        return Err("Boosty creator or authenticated form mismatch".into());
    }
    Ok(())
}

fn fitted(title: &str, limit: usize) -> BrowserResult<String> {
    fit_title(title, limit).map_err(|e| e.to_string())
}

fn enter_title(page: &mut impl BoostyPage, original: &str) -> BrowserResult<String> {
    let desired = match page.title_limit()? {
        Some(limit) => fitted(original, limit)?,
        None => original.to_owned(),
    };
    let observed = page.set_title(&desired)?;
    if observed == desired {
        return Ok(desired);
    }
    // Only a strict prefix proves an undisclosed title length cap.
    if observed.is_empty() || !desired.starts_with(&observed) {
        return Err("Boosty title mutated unexpectedly".into());
    }
    let corrected = fitted(original, observed.encode_utf16().count())?;
    if page.set_title(&corrected)? != corrected {
        return Err("Boosty shortened title not confirmed".into());
    }
    Ok(corrected)
}

fn checkpoint(control: &dyn Control) -> BrowserResult<()> {
    if control.stopped() {
        return Err("Boosty preparation cancelled".into());
    }
    Ok(())
}

fn prepare_options(
    page: &mut impl BoostyPage,
    control: &dyn Control,
    post: &Post<'_>,
) -> BrowserResult<()> {
    trace_step(control, post.id, BoostyStage::Access, || {
        page.set_access(post.access)
    })?;
    checkpoint(control)?;
    if let Ok(name) = tag(post.title) {
        trace_step(control, post.id, BoostyStage::Tag, || page.set_tag(&name))?;
        checkpoint(control)?;
    }
    if let Some(level) = post.level {
        trace_step(control, post.id, BoostyStage::Level, || {
            page.set_level(level)
        })?;
        checkpoint(control)?;
    }
    trace_step(control, post.id, BoostyStage::Schedule, || {
        page.set_schedule(post.date)
    })?;
    checkpoint(control)?;
    Ok(())
}

pub(super) fn prepare(
    page: &mut impl BoostyPage,
    control: &dyn Control,
    post: &Post<'_>,
) -> BrowserResult<String> {
    trace_step(control, post.id, BoostyStage::Preflight, || {
        checkpoint(control)?;
        if post.access.requires_one_time_price() {
            return Err("Boosty one-time price not verified".into());
        }
        post.check_date(control)
    })?;
    trace_step(control, post.id, BoostyStage::OpenForm, || {
        identity(&page.open_form(post.creator)?, post.creator)
    })?;
    checkpoint(control)?;
    let title = trace_step(control, post.id, BoostyStage::Title, || {
        enter_title(page, post.title)
    })?;
    checkpoint(control)?;
    prepare_options(page, control, post)?;
    // Write the book last: access and date can re-render the editor.
    trace_step(control, post.id, BoostyStage::Body, || {
        page.set_body(&post.lines, control)
    })?;
    checkpoint(control)?;
    trace_step(control, post.id, BoostyStage::Validate, || {
        validate(&page.snapshot()?, post, &title)?;
        post.check_date(control)
    })?;
    Ok(title)
}

fn validate(snapshot: &FormSnapshot, post: &Post<'_>, title: &str) -> BrowserResult<()> {
    identity(&snapshot.identity, post.creator)?;
    if snapshot.title != title || !editor_lines_match(&post.lines, &snapshot.blocks) {
        return Err("Boosty title or paragraph readback mismatch".into());
    }
    if snapshot.access != post.access || snapshot.level.as_deref() != post.level {
        return Err("Boosty access or subscription readback mismatch".into());
    }
    if snapshot.scheduled_at != Some(post.date) || !snapshot.submit_ready {
        return Err("Boosty schedule or submit control not confirmed".into());
    }
    Ok(())
}

/// The same preparation as publication, but no SQLite claim or submit.
/// Intended for explicit operator inspection of the local browser form.
pub fn prepare_only(
    page: &mut impl BoostyPage,
    control: &dyn Control,
    creator: &str,
    row: &Value,
) -> BrowserResult<FormSnapshot> {
    let post = parse_post(control, creator, row)?;
    prepare_post_only(page, control, &post)
}

pub(super) fn prepare_post_only(
    page: &mut impl BoostyPage,
    control: &dyn Control,
    post: &Post<'_>,
) -> BrowserResult<FormSnapshot> {
    let title = prepare(page, control, post)?;
    trace_step(control, post.id, BoostyStage::InspectionReadback, || {
        let snapshot = page.snapshot()?;
        validate(&snapshot, post, &title)?;
        post.check_date(control)?;
        Ok(snapshot)
    })
}
