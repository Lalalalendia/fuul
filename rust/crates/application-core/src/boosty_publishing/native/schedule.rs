//! Deferred calendar controls; independent readback is mandatory.
mod date;
mod dom;

use super::{poll, BoostyForm};
use crate::boosty_publishing::page::{BrowserResult, Control};
use chrono::{Datelike, NaiveDateTime, TimeDelta, Timelike};
use serde_json::{json, Value};
use std::time::Duration;

const ROOT: &str = r#"[data-test-id="COMMON_DATENOWORDEFERREDSELECTOR:ROOT"]"#;
const HEADER: &str = ".react-calendar__navigation__label";
const PREV: &str = ".react-calendar__navigation__prev-button";
const NEXT: &str = ".react-calendar__navigation__next-button";

pub(super) fn parse_schedule_summary(text: &str) -> BrowserResult<Option<NaiveDateTime>> {
    date::parse_summary(text)
}

pub(super) fn check_future(target: NaiveDateTime, control: &dyn Control) -> BrowserResult<()> {
    let minimum = control
        .local_now()
        .checked_add_signed(TimeDelta::minutes(1))
        .ok_or("Boosty local clock overflow")?;
    if control.stopped() || target <= minimum || target.second() != 0 || target.nanosecond() != 0 {
        return Err("Boosty deferred date invalid, expired or cancelled".into());
    }
    Ok(())
}

impl BoostyForm<'_> {
    fn calendar_root(&self) -> BrowserResult<Value> {
        self.required(ROOT)
    }

    fn calendar_header(&self) -> BrowserResult<Option<i64>> {
        let value = self.script(dom::HEADER, vec![self.calendar_root()?, json!(HEADER)])?;
        if value.is_null() {
            return Ok(None);
        }
        let text = value.as_str().ok_or("invalid calendar header")?;
        Ok(Some(date::month_key(text)?))
    }

    fn calendar_button(&self, selector: &str) -> BrowserResult<Value> {
        let root = self.calendar_root()?;
        let element = self.script(dom::UNIQUE, vec![root, json!(selector)])?;
        if element.is_null() {
            return Err("missing or ambiguous calendar button".into());
        }
        Ok(element)
    }

    fn click_calendar(&self, selector: &str) -> BrowserResult<()> {
        let button = self.calendar_button(selector)?;
        self.scope()?;
        self.page.click(&button)
    }

    fn open_calendar(&self) -> BrowserResult<()> {
        if self.calendar_header()?.is_some() {
            return Err("Boosty calendar already open".into());
        }
        let toggle = self.script(dom::TOGGLE, vec![self.calendar_root()?])?;
        if toggle.is_null() {
            return Err("Boosty schedule toggle not identified".into());
        }
        self.scope()?;
        self.page.click(&toggle)?;
        poll(Duration::from_secs(3), || {
            Ok(self.calendar_header()?.is_some())
        })
    }

    fn select_day(&self, target: NaiveDateTime, control: &dyn Control) -> BrowserResult<()> {
        let wanted = date::key(target.year(), target.month());
        for _ in 0..=48 {
            check_future(target, control)?;
            let current = self.calendar_header()?.ok_or("Boosty calendar closed")?;
            if current == wanted {
                let button = self.script(
                    dom::DAY,
                    vec![self.calendar_root()?, json!(date::day_labels(target))],
                )?;
                if button.is_null() {
                    return Err("Boosty target day missing, disabled or ambiguous".into());
                }
                self.scope()?;
                return self.page.click(&button);
            }
            if (wanted - current).abs() > 48 {
                return Err("Boosty date exceeds calendar navigation limit".into());
            }
            self.click_calendar(if wanted > current { NEXT } else { PREV })?;
            let next = current + if wanted > current { 1 } else { -1 };
            poll(Duration::from_secs(3), || {
                Ok(self.calendar_header()? == Some(next))
            })?;
        }
        Err("Boosty calendar navigation limit reached".into())
    }

    fn select_time(&self, index: usize, target: u32) -> BrowserResult<()> {
        let box_element = self.script(dom::TIME_BOX, vec![self.calendar_root()?, json!(index)])?;
        if box_element.is_null() {
            return Err("Boosty hour/minute controls missing or ambiguous".into());
        }
        self.scope()?;
        self.page.click(&box_element)?;
        let mut option = Value::Null;
        poll(Duration::from_secs(3), || {
            option = self.script(
                dom::TIME_OPTION,
                vec![self.calendar_root()?, box_element.clone(), json!(target)],
            )?;
            Ok(!option.is_null())
        })?;
        self.scope()?;
        self.page.click(&option)?;
        poll(Duration::from_secs(3), || {
            let selected =
                self.script(dom::TIME_VALUE, vec![self.calendar_root()?, json!(index)])?;
            Ok(selected.as_u64() == Some(u64::from(target)))
        })
    }

    /// The closed control must show an exact date and time; an open picker or
    /// unknown representation is never treated as a confirmed schedule.
    pub fn read_schedule(&self) -> BrowserResult<Option<NaiveDateTime>> {
        if self.calendar_header()?.is_some() {
            return Err("Boosty schedule picker is open".into());
        }
        let summary = self.script(dom::SUMMARY, vec![self.calendar_root()?])?;
        date::parse_summary(summary.as_str().ok_or("missing Boosty schedule summary")?)
    }

    pub fn set_schedule(&self, target: NaiveDateTime, control: &dyn Control) -> BrowserResult<()> {
        check_future(target, control)?;
        if self.read_schedule().ok().flatten() == Some(target) {
            return Ok(());
        }
        self.open_calendar()?;
        self.select_day(target, control)?;
        check_future(target, control)?;
        self.select_time(0, target.hour())?;
        check_future(target, control)?;
        self.select_time(1, target.minute())?;
        check_future(target, control)?;
        let apply = self.script(dom::APPLY, vec![self.calendar_root()?])?;
        if apply.is_null() {
            return Err("Boosty calendar apply control not identified".into());
        }
        self.scope()?;
        self.page.click(&apply)?;
        poll(Duration::from_secs(3), || {
            Ok(self.read_schedule().ok().flatten() == Some(target))
        })?;
        check_future(target, control)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::NaiveDate;

    struct Clock(NaiveDateTime, bool);

    impl Control for Clock {
        fn stopped(&self) -> bool {
            self.1
        }
        fn local_now(&self) -> NaiveDateTime {
            self.0
        }
    }

    #[test]
    fn expired_near_and_cancelled_dates_fail_before_opening() {
        let now = NaiveDate::from_ymd_opt(2027, 1, 1)
            .unwrap()
            .and_hms_opt(12, 0, 0)
            .unwrap();
        let clock = Clock(now, false);
        assert!(check_future(now, &clock).is_err());
        assert!(check_future(now + TimeDelta::minutes(1), &clock).is_err());
        assert!(check_future(now + TimeDelta::minutes(2), &clock).is_ok());
        assert!(check_future(now + TimeDelta::seconds(125), &clock).is_err());
        assert!(check_future(now + TimeDelta::days(1), &Clock(now, true)).is_err());
    }
}
