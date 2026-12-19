//! Stateful recorded Boosty form; production browser is never constructed.
use chrono::NaiveDateTime;
use fuul_application_core::boosty_publishing::{
    publish_one, Access, BoostyPage, Control, FormIdentity, FormSnapshot, PublishResult, Receipt,
};
use fuul_storage_core::{
    project_store::{publication_review::BoostyReviewRequest, ProjectStore},
    Result,
};
use serde_json::{json, Value};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

struct Clock {
    now: NaiveDateTime,
    stop: Arc<AtomicBool>,
}

impl Control for Clock {
    fn stopped(&self) -> bool {
        self.stop.load(Ordering::Acquire)
    }
    fn local_now(&self) -> NaiveDateTime {
        self.now
    }
}

type PageResult<T> = std::result::Result<T, String>;

struct Page {
    form: FormSnapshot,
    id: i64,
    submitted: bool,
}

impl Page {
    fn new(creator: &str, id: i64) -> Self {
        Self {
            form: FormSnapshot {
                identity: FormIdentity {
                    url: format!("https://boosty.to/{creator}/new-post"),
                    creator: creator.to_owned(),
                    authenticated: true,
                },
                title: String::new(),
                blocks: Vec::new(),
                access: Access::Public,
                level: None,
                scheduled_at: None,
                submit_ready: true,
            },
            id,
            submitted: false,
        }
    }
}

impl BoostyPage for Page {
    fn open_form(&mut self, creator: &str) -> PageResult<FormIdentity> {
        if creator != self.form.identity.creator {
            return Err("recorded creator mismatch".into());
        }
        Ok(self.form.identity.clone())
    }
    fn title_limit(&mut self) -> PageResult<Option<usize>> {
        Ok(None)
    }
    fn set_title(&mut self, title: &str) -> PageResult<String> {
        self.form.title = title.to_owned();
        Ok(self.form.title.clone())
    }
    fn set_access(&mut self, access: Access) -> PageResult<()> {
        self.form.access = access;
        Ok(())
    }
    fn set_tag(&mut self, _: &str) -> PageResult<()> {
        Ok(())
    }
    fn set_level(&mut self, level: &str) -> PageResult<()> {
        self.form.level = Some(level.to_owned());
        Ok(())
    }
    fn set_schedule(&mut self, target: NaiveDateTime) -> PageResult<()> {
        self.form.scheduled_at = Some(target);
        Ok(())
    }
    fn set_body(&mut self, lines: &[String], control: &dyn Control) -> PageResult<()> {
        for line in lines {
            if control.stopped() {
                return Err("cancelled recorded preparation".into());
            }
            self.form.blocks.push(line.clone());
        }
        Ok(())
    }
    fn snapshot(&mut self) -> PageResult<FormSnapshot> {
        Ok(self.form.clone())
    }
    fn submit(&mut self) -> PageResult<()> {
        if self.submitted || self.form.scheduled_at.is_none() {
            return Err("recorded submit not admitted".into());
        }
        self.submitted = true;
        Ok(())
    }
    fn receipt(&mut self) -> PageResult<Receipt> {
        if !self.submitted {
            return Err("no recorded submit".into());
        }
        Ok(Receipt {
            url: format!(
                "https://boosty.to/{}/posts/{:032x}",
                self.form.identity.creator, self.id
            ),
            title: self.form.title.clone(),
            scheduled_at: self.form.scheduled_at,
        })
    }
}

pub(super) fn run(
    store: &mut ProjectStore,
    request: &BoostyReviewRequest,
    expected: &str,
    now: NaiveDateTime,
    stop: Arc<AtomicBool>,
) -> Result<(Value, usize)> {
    let review = store.review_boosty(request, &now.format("%Y-%m-%dT%H:%M:%S").to_string())?;
    review.require(expected)?;
    let creator = review.summary["creator"]
        .as_str()
        .ok_or("missing creator")?;
    let items = review.summary["items"].as_array().ok_or("missing posts")?;
    let clock = Clock { now, stop };
    let mut rows = Vec::new();
    let mut saved = 0;
    for item in items {
        if clock.stopped() {
            break;
        }
        let id = item["id"].as_i64().ok_or("invalid post identity")?;
        if store.boosty_post(id)?["project_id"] != request.project {
            return Err("recorded post outside project".into());
        }
        let mut page = Page::new(creator, id);
        let result = publish_one(store, &mut page, &clock, id, request.account)?;
        let status = match result {
            PublishResult::Scheduled { .. } => {
                saved += 1;
                "scheduled"
            }
            PublishResult::Cancelled => "cancelled",
            PublishResult::Failed(_) => "failed",
            PublishResult::Uncertain(_) => "uncertain",
        };
        rows.push(json!({"id":id,"status":status}));
        if status != "scheduled" {
            break;
        }
    }
    Ok((json!({"results":rows}), saved))
}
