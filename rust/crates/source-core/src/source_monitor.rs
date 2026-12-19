//! Pure source monitor policy. No clock reads, networking or database writes.
use crate::reader_page::TocEntry;
use chrono::{DateTime, Utc};
use regex::Regex;
use sha2::{Digest, Sha256};
use std::{collections::BTreeSet, sync::OnceLock};

const MAX_TOC: usize = 5000;
const BACKOFF_MINUTES: [i64; 6] = [30, 60, 180, 360, 720, 1440];

/// Stable identity for ordinary HTTP(S) chapter URLs, not book URLs.
/// Keep case-sensitive paths and query strings; ignore fragments and www.
fn identity(value: &str) -> Option<String> {
    static URL: OnceLock<Regex> = OnceLock::new();
    let value = value.trim();
    if value.chars().any(char::is_whitespace) {
        return None;
    }
    let captures = URL
        .get_or_init(|| {
            Regex::new(
                r"(?i)^https?://([a-z0-9.-]+)(?::[0-9]{1,5})?(/[^?#]*)?(?:\?([^#]*))?(?:#.*)?$",
            )
            .unwrap()
        })
        .captures(value)?;
    let host = captures.get(1)?.as_str().to_lowercase();
    let host = host.strip_prefix("www.").unwrap_or(&host);
    let mut path = String::new();
    for ch in captures.get(2).map_or("/", |m| m.as_str()).chars() {
        if ch != '/' || !path.ends_with('/') {
            path.push(ch);
        }
    }
    let path = if path == "/" {
        "/"
    } else {
        path.trim_end_matches('/')
    };
    let query = captures.get(3).map_or("", |m| m.as_str()).trim();
    if query.is_empty() {
        Some(format!("{host}{path}"))
    } else {
        Some(format!("{host}{path}?{query}"))
    }
}

fn identities(rows: &[TocEntry]) -> Result<Vec<String>, &'static str> {
    let mut seen = BTreeSet::new();
    let mut ids = Vec::new();
    for row in rows {
        if row.title.trim().is_empty() || row.title.len() > 1024 || row.url.len() > 200 {
            return Err("invalid monitor catalog entry");
        }
        let id = identity(&row.url).ok_or("unsupported chapter identity")?;
        if !seen.insert(id.clone()) {
            return Err("duplicate monitor chapter identity");
        }
        ids.push(id);
    }
    Ok(ids)
}

#[derive(Debug, PartialEq, Eq)]
pub struct AppendPlan {
    pub appended: Vec<TocEntry>,
    pub count: usize,
    pub digest: String,
}

/// Preserve every old row. Only a strictly verified suffix may be proposed.
/// Repeated titles at distinct chapter URLs are not silently discarded.
pub fn plan_append(
    before: &[TocEntry],
    remote: &[TocEntry],
    cached_count: usize,
) -> Result<AppendPlan, &'static str> {
    if before.len() != cached_count || remote.is_empty() || remote.len() > MAX_TOC {
        return Err("missing or incomplete monitor catalog");
    }
    let old = identities(before)?;
    let new = identities(remote)?;
    if !new.starts_with(&old) {
        return Err("catalog is not append-only");
    }
    Ok(AppendPlan {
        appended: remote[old.len()..].to_vec(),
        count: new.len(),
        digest: format!("{:x}", Sha256::digest(new.join("\n").as_bytes())),
    })
}

pub fn utc_iso(seconds: i64) -> Option<String> {
    Some(
        DateTime::<Utc>::from_timestamp(seconds, 0)?
            .format("%Y-%m-%dT%H:%M:%SZ")
            .to_string(),
    )
}

/// Match the legacy stable six-hour bucket and +/- 15 minute jitter.
pub fn success_next_check_at(source: i64, hours: i64, now: i64) -> Option<String> {
    if source <= 0 {
        return None;
    }
    let hours = if hours == 0 { 6 } else { hours.max(1) };
    let bucket = now.div_euclid(21600);
    let seed = Sha256::digest(format!("{source}:{bucket}").as_bytes());
    let raw = u32::from_be_bytes([seed[0], seed[1], seed[2], seed[3]]);
    let jitter = i64::from(raw % 1801) - 900;
    let delay = hours.checked_mul(3600)?.checked_add(jitter)?.max(900);
    utc_iso(now.checked_add(delay)?)
}

pub fn failure_next_check_at(errors: i64, now: i64) -> Option<String> {
    let index = (errors.clamp(1, 6) - 1) as usize;
    utc_iso(now.checked_add(BACKOFF_MINUTES[index] * 60)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(title: &str, url: &str) -> TocEntry {
        TocEntry {
            title: title.into(),
            url: url.into(),
        }
    }

    #[test]
    fn exact_legacy_schedule_and_overflow_refusal() {
        let now = 1787529600;
        assert_eq!(
            success_next_check_at(11, 6, now).as_deref(),
            Some("2026-08-24T05:52:54Z")
        );
        assert_eq!(
            success_next_check_at(12, 6, now).as_deref(),
            Some("2026-08-24T06:11:48Z")
        );
        for (errors, expected) in [
            (0, "2026-08-24T00:30:00Z"),
            (2, "2026-08-24T01:00:00Z"),
            (3, "2026-08-24T03:00:00Z"),
            (4, "2026-08-24T06:00:00Z"),
            (5, "2026-08-24T12:00:00Z"),
            (6, "2026-08-25T00:00:00Z"),
            (99, "2026-08-25T00:00:00Z"),
        ] {
            assert_eq!(
                failure_next_check_at(errors, now).as_deref(),
                Some(expected)
            );
        }
        assert!(success_next_check_at(11, i64::MAX, now).is_none());
        assert!(failure_next_check_at(1, i64::MAX).is_none());
    }

    #[test]
    fn append_only_preserves_distinct_chapter_identities() {
        let first = row("Old title", "https://www.example.test/book/1");
        let second = row("Second", "https://example.test/book/2");
        let before = vec![first.clone(), second.clone()];
        let third = row("Second", "https://example.test/book/3");
        let alias = row("Renamed", "http://example.test/book//1/#anchor");
        let remote = vec![alias, second.clone(), third.clone()];
        let plan = plan_append(&before, &remote, 2).unwrap();
        assert_eq!(plan.appended, vec![third.clone()]);
        assert_eq!(plan.count, 3);
        assert_eq!(plan.digest.len(), 64);
        assert_eq!(before[0], first);
        assert!(plan_append(&before, &remote[..1], 2).is_err());
        assert!(plan_append(&before, &[second, first], 2).is_err());
        assert!(plan_append(&before, &remote, 3).is_err());
        assert!(plan_append(&[], &[], 0).is_err());
        let duplicate = vec![third.clone(), third];
        assert!(plan_append(&[], &duplicate, 0).is_err());
        assert_ne!(
            identity("https://example.test/book/1?q=a"),
            identity("https://example.test/book/1?q=b")
        );
    }
}
