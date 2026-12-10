//! Russian calendar month/day labels and strict closed summary parsing.
use crate::boosty_publishing::page::BrowserResult;
use chrono::{Datelike, NaiveDateTime};

const MONTHS: [&str; 12] = [
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
];
const GENITIVE: [&str; 12] = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
];

pub(super) fn key(year: i32, month: u32) -> i64 {
    i64::from(year) * 12 + i64::from(month)
}

pub(super) fn month_key(text: &str) -> BrowserResult<i64> {
    let lower = text.to_lowercase();
    let mut parts = lower.split_whitespace();
    let month = parts.next().ok_or("missing calendar month")?;
    let year: i32 = parts
        .next()
        .ok_or("missing calendar year")?
        .parse()
        .map_err(|_| "invalid calendar year")?;
    if parts.next().is_some() || !(1..=9999).contains(&year) {
        return Err("ambiguous calendar header".into());
    }
    let month = MONTHS
        .iter()
        .position(|value| *value == month)
        .ok_or("unknown Russian calendar month")?;
    Ok(key(year, month as u32 + 1))
}

pub(super) fn day_labels(target: NaiveDateTime) -> Vec<String> {
    let month = GENITIVE[target.month0() as usize];
    let base = format!("{} {month} {}", target.day(), target.year());
    vec![base.clone(), format!("{base} г."), format!("{base} г")]
}

pub(super) fn parse_summary(text: &str) -> BrowserResult<Option<NaiveDateTime>> {
    let normalized = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if normalized.eq_ignore_ascii_case("now") || normalized.to_lowercase() == "сейчас" {
        return Ok(None);
    }
    // Only complete known representations are admitted. No guessed year,
    // implicit current date, timezone stripping, or partial text matching.
    for pattern in [
        "%d.%m.%Y %H:%M",
        "%d.%m.%Y, %H:%M",
        "%d.%m.%Y в %H:%M",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M",
    ] {
        if let Ok(date) = NaiveDateTime::parse_from_str(&normalized, pattern) {
            return Ok(Some(date));
        }
    }
    parse_russian(&normalized).map(Some)
}

fn parse_russian(text: &str) -> BrowserResult<NaiveDateTime> {
    let lower = text.to_lowercase();
    let parts: Vec<_> = lower.split_whitespace().collect();
    let [day, month, year, tail @ ..] = parts.as_slice() else {
        return Err("unknown Boosty date summary".into());
    };
    let month = GENITIVE
        .iter()
        .position(|value| value == month)
        .ok_or("unknown Boosty summary month")?
        + 1;
    let time = match tail {
        [time] => time,
        ["в" | "г." | "г", time] => time,
        ["г." | "г", "в", time] => time,
        _ => return Err("ambiguous Boosty date summary".into()),
    };
    let iso = format!("{day}.{month}.{} {time}", year.trim_end_matches(','));
    NaiveDateTime::parse_from_str(&iso, "%d.%m.%Y %H:%M")
        .map_err(|_| "invalid Boosty date summary".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn all_months_and_year_boundaries() {
        for (index, month) in MONTHS.iter().enumerate() {
            assert_eq!(
                month_key(&format!("{} 2027", month.to_uppercase())).unwrap(),
                key(2027, index as u32 + 1)
            );
        }
        assert_eq!(key(2027, 1) - key(2026, 12), 1);
        assert!(month_key("ЯНВАРЬ").is_err());
        assert!(month_key("ЯНВАРЬ 2027 2028").is_err());
    }

    #[test]
    fn exact_date_readback_requires_full_valid_date_and_time() {
        let expected = NaiveDateTime::parse_from_str("2027-01-10T18:05", "%Y-%m-%dT%H:%M").unwrap();
        for value in [
            "10.01.2027, 18:05",
            "10 января 2027 г. в 18:05",
            "10 января 2027, 18:05",
            "2027-01-10T18:05",
        ] {
            assert_eq!(parse_summary(value).unwrap(), Some(expected));
        }
        assert_eq!(parse_summary("СЕЙЧАС").unwrap(), None);
        for value in [
            "10 января в 18:05",
            "31.02.2027 18:05",
            "10.01.2027 18:05 UTC",
            "10.01.2027",
            "2027-01-10T18:05:01",
        ] {
            assert!(parse_summary(value).is_err());
        }
        assert_eq!(day_labels(expected)[0], "10 января 2027");
    }
}
