use super::{
    form::Post,
    page::{
        Access, BoostyPage, BoostyStage, BoostyStagePhase, BoostyTrace, BrowserResult, Control,
        FormIdentity, FormSnapshot, Receipt,
    },
    runner::{drive, PublishResult},
};
use chrono::NaiveDateTime;
use serde_json::{json, Value};
use std::cell::{Cell, RefCell};

fn date(raw: &str) -> NaiveDateTime {
    NaiveDateTime::parse_from_str(raw, "%Y-%m-%dT%H:%M").unwrap()
}

fn row() -> Value {
    let body = "Глава 1\n\nТекст 🐼";
    json!({
        "id":17,"title":"Длинное название(17)","body_text":body,"char_count":body.chars().count(),
        "access_mode":"subscribers","subscription_level_id":3,
        "subscription_level_name":"Базовый","scheduled_at":"2027-01-10T18:00"
    })
}

struct Clock {
    stop: Cell<bool>,
    now: NaiveDateTime,
    traces: RefCell<Vec<BoostyTrace>>,
}

impl Clock {
    fn new() -> Self {
        Self {
            stop: Cell::new(false),
            now: date("2027-01-09T18:00"),
            traces: RefCell::new(Vec::new()),
        }
    }
}

impl Control for Clock {
    fn stopped(&self) -> bool {
        self.stop.get()
    }
    fn local_now(&self) -> NaiveDateTime {
        self.now
    }

    fn trace(&self, event: BoostyTrace) {
        self.traces.borrow_mut().push(event);
    }
}

struct Page<'a> {
    clock: &'a Clock,
    form: FormSnapshot,
    receipt_url: String,
    calls: Vec<&'static str>,
    limit: Option<usize>,
    implicit_limit: Option<usize>,
    broken_body: bool,
    wrong_schedule: bool,
    wrong_level: bool,
    wrong_access: bool,
    broken_submit: bool,
    wrong_receipt: bool,
    no_receipt: bool,
    stop_after_body: bool,
    stop_after_submit: bool,
}

impl<'a> Page<'a> {
    fn new(clock: &'a Clock) -> Self {
        Self {
            clock,
            form: FormSnapshot {
                identity: FormIdentity {
                    url: "https://boosty.to/owner/new-post".into(),
                    creator: "owner".into(),
                    authenticated: true,
                },
                title: String::new(),
                blocks: Vec::new(),
                access: Access::Public,
                level: None,
                scheduled_at: None,
                submit_ready: true,
            },
            receipt_url: "https://boosty.to/owner/posts/abcdef1234".into(),
            calls: Vec::new(),
            limit: None,
            implicit_limit: None,
            broken_body: false,
            wrong_schedule: false,
            wrong_level: false,
            wrong_access: false,
            broken_submit: false,
            wrong_receipt: false,
            no_receipt: false,
            stop_after_body: false,
            stop_after_submit: false,
        }
    }
}

impl BoostyPage for Page<'_> {
    fn open_form(&mut self, _: &str) -> BrowserResult<FormIdentity> {
        self.calls.push("open");
        Ok(self.form.identity.clone())
    }
    fn title_limit(&mut self) -> BrowserResult<Option<usize>> {
        Ok(self.limit)
    }
    fn set_title(&mut self, title: &str) -> BrowserResult<String> {
        self.calls.push("title");
        self.form.title = title
            .chars()
            .take(self.implicit_limit.unwrap_or(usize::MAX))
            .collect();
        Ok(self.form.title.clone())
    }
    fn set_access(&mut self, access: Access) -> BrowserResult<()> {
        self.calls.push("access");
        if !self.wrong_access {
            self.form.access = access;
        }
        Ok(())
    }
    fn set_tag(&mut self, name: &str) -> BrowserResult<()> {
        self.calls.push("tag");
        assert_eq!(name, "Длинное название");
        Ok(())
    }
    fn set_level(&mut self, level: &str) -> BrowserResult<()> {
        self.calls.push("level");
        self.form.level = Some(
            if self.wrong_level {
                "Другой"
            } else {
                level
            }
            .into(),
        );
        Ok(())
    }
    fn set_schedule(&mut self, target: NaiveDateTime) -> BrowserResult<()> {
        self.calls.push("schedule");
        if !self.wrong_schedule {
            self.form.scheduled_at = Some(target);
        }
        Ok(())
    }
    fn set_body(&mut self, lines: &[String], _: &dyn Control) -> BrowserResult<()> {
        self.calls.push("body");
        self.form.blocks = lines.to_vec();
        if self.broken_body {
            self.form.blocks.retain(|line| !line.is_empty());
        }
        if self.stop_after_body {
            self.clock.stop.set(true);
        }
        Ok(())
    }
    fn snapshot(&mut self) -> BrowserResult<FormSnapshot> {
        self.calls.push("verify");
        Ok(self.form.clone())
    }
    fn submit(&mut self) -> BrowserResult<()> {
        self.calls.push("submit");
        if self.stop_after_submit {
            self.clock.stop.set(true);
        }
        if self.broken_submit {
            return Err("click timeout".into());
        }
        Ok(())
    }
    fn receipt(&mut self) -> BrowserResult<Receipt> {
        self.calls.push("receipt");
        if self.no_receipt {
            return Err("receipt timeout".into());
        }
        Ok(Receipt {
            url: self.receipt_url.clone(),
            title: if self.wrong_receipt {
                "other".into()
            } else {
                self.form.title.clone()
            },
            scheduled_at: self.form.scheduled_at,
        })
    }
}

fn run(page: &mut Page<'_>, row: &Value) -> PublishResult {
    let post = Post::from_row("owner", row).unwrap();
    let clock = page.clock;
    drive(page, clock, &post)
}

#[test]
fn verified_form_order_and_stop_after_click_preserve_receipt() {
    let clock = Clock::new();
    let mut page = Page::new(&clock);
    page.limit = Some(12);
    page.stop_after_submit = true;
    assert!(matches!(
        run(&mut page, &row()),
        PublishResult::Scheduled { .. }
    ));
    assert_eq!(
        page.calls,
        [
            "open", "title", "access", "tag", "level", "schedule", "body", "verify", "submit",
            "receipt"
        ]
    );
    assert!(page.form.title.ends_with("(17)"));
    assert_eq!(page.form.blocks, ["Глава 1", "", "Текст 🐼"]);
}

#[test]
fn implicit_title_limit_recomposes_part_suffix_once() {
    let clock = Clock::new();
    let mut page = Page::new(&clock);
    page.implicit_limit = Some(10);
    assert!(matches!(
        run(&mut page, &row()),
        PublishResult::Scheduled { .. }
    ));
    assert_eq!(page.calls.iter().filter(|c| **c == "title").count(), 2);
    assert!(page.form.title.ends_with("(17)"));
}

#[test]
fn all_form_readback_mismatches_block_submit() {
    let clock = Clock::new();
    for case in 0..7 {
        let mut page = Page::new(&clock);
        match case {
            0 => page.broken_body = true,
            1 => page.wrong_schedule = true,
            2 => page.wrong_level = true,
            3 => page.wrong_access = true,
            4 => page.form.identity.creator = "other".into(),
            5 => page.form.identity.authenticated = false,
            _ => page.form.submit_ready = false,
        }
        assert!(matches!(run(&mut page, &row()), PublishResult::Failed(_)));
        assert!(!page.calls.contains(&"submit"));
    }
}

#[test]
fn overdue_and_cancelled_posts_are_never_sent() {
    let clock = Clock::new();
    let mut page = Page::new(&clock);
    let mut expired = row();
    expired["scheduled_at"] = json!("2027-01-09T18:01");
    assert!(matches!(run(&mut page, &expired), PublishResult::Failed(_)));
    assert!(page.calls.is_empty());
    page.stop_after_body = true;
    assert_eq!(run(&mut page, &row()), PublishResult::Cancelled);
    assert!(!page.calls.contains(&"submit"));
}

#[test]
fn every_post_click_error_is_uncertain_and_never_retried() {
    let clock = Clock::new();
    for case in 0..4 {
        let mut page = Page::new(&clock);
        match case {
            0 => page.broken_submit = true,
            1 => page.no_receipt = true,
            2 => page.wrong_receipt = true,
            _ => page.receipt_url = "https://boosty.to/other/posts/abcdef1234".into(),
        }
        assert!(matches!(
            run(&mut page, &row()),
            PublishResult::Uncertain(_)
        ));
        assert_eq!(page.calls.iter().filter(|c| **c == "submit").count(), 1);
    }
}

#[test]
fn invalid_payload_and_unsupported_paid_modes_are_rejected() {
    for (mode, level) in [("once", Value::Null), ("subscribers_or_once", json!(3))] {
        let clock = Clock::new();
        let mut page = Page::new(&clock);
        let mut data = row();
        data["access_mode"] = json!(mode);
        data["subscription_level_id"] = level;
        assert!(Post::from_row("owner", &data).is_err());
        assert!(super::prepare_only(&mut page, &clock, "owner", &data).is_err());
        assert!(page.calls.is_empty());
    }
    let mut data = row();
    data["char_count"] = json!(1);
    assert!(Post::from_row("owner", &data).is_err());
    assert!(Post::from_row("other/new-post", &row()).is_err());
}

#[test]
fn explicit_form_test_never_clicks_publish() {
    let clock = Clock::new();
    let mut page = Page::new(&clock);
    let observed = super::prepare_only(&mut page, &clock, "owner", &row()).unwrap();
    assert_eq!(observed.title, "Длинное название(17)");
    assert!(!page.calls.contains(&"submit"));
    assert!(!page.calls.contains(&"receipt"));
}

fn stages(clock: &Clock) -> Vec<(BoostyStage, BoostyStagePhase)> {
    clock
        .traces
        .borrow()
        .iter()
        .map(|trace| {
            assert_eq!(trace.post_id, Some(17));
            (trace.stage, trace.phase)
        })
        .collect()
}

#[test]
fn successful_submission_reports_each_completed_stage_in_order() {
    let clock = Clock::new();
    let mut page = Page::new(&clock);
    assert!(matches!(
        run(&mut page, &row()),
        PublishResult::Scheduled { .. }
    ));
    let expected = [
        BoostyStage::Preflight,
        BoostyStage::OpenForm,
        BoostyStage::Title,
        BoostyStage::Access,
        BoostyStage::Tag,
        BoostyStage::Level,
        BoostyStage::Schedule,
        BoostyStage::Body,
        BoostyStage::Validate,
        BoostyStage::SubmitAttempt,
        BoostyStage::Receipt,
    ]
    .into_iter()
    .flat_map(|stage| {
        [
            (stage, BoostyStagePhase::Started),
            (stage, BoostyStagePhase::Succeeded),
        ]
    })
    .collect::<Vec<_>>();
    assert_eq!(stages(&clock), expected);
}

#[test]
fn failed_readback_and_unconfirmed_receipt_have_distinct_stage_boundaries() {
    let clock = Clock::new();
    let mut page = Page::new(&clock);
    page.broken_body = true;
    assert!(matches!(run(&mut page, &row()), PublishResult::Failed(_)));
    let trace = stages(&clock);
    assert_eq!(
        trace.last(),
        Some(&(BoostyStage::Validate, BoostyStagePhase::Failed))
    );
    assert!(!trace
        .iter()
        .any(|(stage, _)| *stage == BoostyStage::SubmitAttempt));

    clock.traces.borrow_mut().clear();
    let mut page = Page::new(&clock);
    page.wrong_receipt = true;
    assert!(matches!(
        run(&mut page, &row()),
        PublishResult::Uncertain(_)
    ));
    let trace = stages(&clock);
    assert_eq!(
        trace.last(),
        Some(&(BoostyStage::Receipt, BoostyStagePhase::Failed))
    );
    assert_eq!(
        trace
            .iter()
            .filter(|(stage, phase)| *stage == BoostyStage::SubmitAttempt
                && *phase == BoostyStagePhase::Started)
            .count(),
        1
    );
}

#[test]
fn inspection_reports_payload_and_extra_readback_without_submit_or_receipt() {
    let clock = Clock::new();
    let mut page = Page::new(&clock);
    super::prepare_only(&mut page, &clock, "owner", &row()).unwrap();
    let trace = stages(&clock);
    assert_eq!(
        trace.first(),
        Some(&(BoostyStage::Payload, BoostyStagePhase::Started))
    );
    assert_eq!(
        trace.last(),
        Some(&(BoostyStage::InspectionReadback, BoostyStagePhase::Succeeded))
    );
    assert!(!trace.iter().any(|(stage, _)| matches!(
        stage,
        BoostyStage::SubmitAttempt
            | BoostyStage::Receipt
            | BoostyStage::Claim
            | BoostyStage::Settlement
    )));
}
