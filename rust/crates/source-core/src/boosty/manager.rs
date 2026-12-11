//! Deterministic local-calendar validation for manual queue changes.
use crate::book_text::Result;
use chrono::{NaiveDateTime, TimeDelta, Timelike};

fn parse(raw: &str) -> Result<NaiveDateTime> {
    let text = raw.trim().replace(' ', "T");
    let date = NaiveDateTime::parse_from_str(&text, "%Y-%m-%dT%H:%M")
        .or_else(|_| NaiveDateTime::parse_from_str(&text, "%Y-%m-%dT%H:%M:%S"))?;
    if date.format("%Y").to_string().len() != 4 {
        return Err("unsupported Boosty calendar year".into());
    }
    Ok(date)
}

pub fn normalize_schedule(raw: &str) -> Result<String> {
    if raw.trim().is_empty() {
        return Ok(String::new());
    }
    Ok(parse(raw)?.format("%Y-%m-%dT%H:%M").to_string())
}

pub fn future_schedule(raw: &str, now: &str) -> Result<String> {
    let date = parse(raw)?
        .with_second(0)
        .and_then(|d| d.with_nanosecond(0))
        .ok_or("invalid local schedule")?;
    let minimum = parse(now)?
        .checked_add_signed(TimeDelta::minutes(1))
        .ok_or("local clock overflow")?;
    if date <= minimum {
        return Err("Boosty schedule must be later than now plus one minute".into());
    }
    Ok(date.format("%Y-%m-%dT%H:%M").to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_minute_and_local_calendar_validation() {
        assert_eq!(
            normalize_schedule("2031-02-01 09:12:42").unwrap(),
            "2031-02-01T09:12"
        );
        assert_eq!(normalize_schedule("").unwrap(), "");
        for bad in ["2031-02-30T09:12", "2031-02-01T09:12Z", "tomorrow"] {
            assert!(normalize_schedule(bad).is_err());
        }
        let now = "2031-02-01T09:10:30";
        assert!(future_schedule("2031-02-01T09:11:59", now).is_err());
        assert_eq!(
            future_schedule("2031-02-01T09:12", now).unwrap(),
            "2031-02-01T09:12"
        );
    }
}
