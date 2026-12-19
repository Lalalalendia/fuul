//! Stateful, network-free Rulate page for disposable publication acceptance.
#[path = "rulate_recorded/ads.rs"]
mod ads;

use fuul_application_core::rulate_publishing::{
    batch::{publish_batch, BatchOptions},
    Command, PublishClock, PublishPolicy, RulatePage,
};
use fuul_storage_core::{
    project_store::{publication_review::RulateReviewRequest, ProjectStore},
    Result,
};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};

struct Clock {
    stop: Arc<AtomicBool>,
    seconds: f64,
}

impl PublishClock for Clock {
    fn now(&self) -> f64 {
        self.seconds
    }
    fn stopped(&self) -> bool {
        self.stop.load(Ordering::Acquire)
    }
    fn wait(&mut self, seconds: f64) -> bool {
        // Recorded pacing, not a real wall-clock wait.
        self.seconds += seconds;
        !self.stopped()
    }
}

pub(super) type PageResult = std::result::Result<Value, String>;

pub(super) struct Page {
    base: String,
    account: i64,
    url: String,
    ids: std::collections::VecDeque<i64>,
    current: i64,
    draft: Value,
    pending: Value,
    imported: bool,
    rows: BTreeMap<i64, Value>,
    bodies: BTreeMap<i64, Value>,
    toc_reads: usize,
    ads: ads::Fixture,
}

impl Page {
    pub(super) fn new(book: i64, account: i64, ids: std::collections::VecDeque<i64>) -> Self {
        Self {
            base: format!("https://tl.rulate.ru/book/{book}"),
            account,
            url: String::new(),
            ids,
            current: 0,
            draft: Value::Null,
            pending: Value::Null,
            imported: false,
            rows: BTreeMap::new(),
            bodies: BTreeMap::new(),
            toc_reads: 0,
            ads: ads::Fixture::default(),
        }
    }

    pub(super) fn seed_chapter(&mut self, chapter: i64, body: &str, notice: Option<&str>) {
        self.rows.insert(chapter, json!({"title":"Recorded"}));
        self.set_fixture_body(chapter, body);
        if let Some(html) = notice {
            self.ads.seed_notice(chapter, html.to_owned());
        }
    }

    pub(super) fn set_fixture_body(&mut self, chapter: i64, body: &str) {
        self.bodies.insert(chapter, json!(body));
    }

    pub(super) fn fixture_notice(&self, chapter: i64) -> Option<&String> {
        self.ads.saved().get(&chapter)
    }

    pub(super) fn fixture_body(&self, chapter: i64) -> Option<&Value> {
        self.bodies.get(&chapter)
    }

    fn snapshot(&mut self) -> PageResult {
        if self.url != self.base {
            return Err("recorded TOC outside selected book".into());
        }
        self.toc_reads += 1;
        let items: Vec<_> = self
            .rows
            .iter()
            .map(|(id, row)| {
                json!({"dataId":id.to_string(),"rowId":"","title":row["title"],
                    "href":format!("{}/{id}",self.base),"isPaid":row["paid"],
                    "isDelayed":row["delayed"],"scheduleText":"","chapterStatus":row["status"]})
            })
            .collect();
        Ok(json!({"bookDetected":true,"tocComplete":true,"rowCount":items.len(),"items":items}))
    }

    fn navigate(&mut self, url: &str) -> PageResult {
        if url == self.base {
            self.current = 0;
        } else if url == format!("{}/0/edit", self.base) {
            self.current = 0;
            self.imported = false;
            self.draft = json!({"title":"","status":"","paid":false,"delayed":false});
        } else {
            let id = url
                .strip_prefix(&format!("{}/", self.base))
                .map(|s| s.strip_suffix("/edit").unwrap_or(s))
                .and_then(|s| s.parse::<i64>().ok())
                .filter(|id| self.rows.contains_key(id))
                .ok_or("unknown recorded chapter")?;
            self.current = id;
        }
        self.url = url.to_owned();
        Ok(Value::Null)
    }

    fn click(&mut self, selector: &str) -> PageResult {
        match selector {
            "button.btn.save" if self.current == 0 => self.imported = true,
            "#sendTranslate" if self.current > 0 && self.pending.is_string() => {
                self.bodies.insert(self.current, self.pending.take());
            }
            "button[name='yt0']"
            | "button:has-text('Далее')"
            | "div.tools > a.edit[title='Редактировать перевод']" => {}
            _ => return Err("unsupported recorded click".into()),
        }
        Ok(Value::Null)
    }

    fn evaluate(&mut self, script: &str, argument: Value, in_frame: bool) -> PageResult {
        if in_frame {
            self.pending = argument;
            Ok(json!(true))
        } else if let Some(result) = self.ads.evaluate(
            script,
            &argument,
            self.current,
            self.bodies.get(&self.current),
        ) {
            result
        } else if script.contains("tocComplete") && script.contains("chapter_row") {
            self.snapshot()
        } else if script.contains("title.value.trim()") {
            self.rows
                .get(&self.current)
                .cloned()
                .ok_or_else(|| "missing recorded metadata".into())
        } else if script.contains("el.value = 'a'") {
            Ok(json!(true))
        } else {
            Err("unknown recorded evaluation".into())
        }
    }

    fn created(&mut self) -> PageResult {
        if !self.imported || self.draft["title"].as_str().is_none_or(str::is_empty) {
            return Err("recorded create has no confirmed form".into());
        }
        self.current = self.ids.pop_front().ok_or("no recorded chapter identity")?;
        self.rows.insert(self.current, self.draft.clone());
        self.url = format!("{}/{}", self.base, self.current);
        self.imported = false;
        Ok(json!(self.url))
    }
}

impl RulatePage for Page {
    fn perform(&mut self, command: Command<'_>) -> PageResult {
        match command {
            Command::Navigate { url, .. } => self.navigate(url),
            Command::CurrentUrl => Ok(json!(self.url)),
            Command::AccountId => Ok(json!(self.account)),
            Command::Visible { selectors } => Ok(json!(
                selectors[0].contains("logout") || self.ads.visible(selectors[0])
            )),
            Command::Fill {
                selector: "#Chapter_title",
                value,
            } => {
                self.draft["title"] = json!(value);
                Ok(Value::Null)
            }
            Command::Select {
                selector: "#Chapter_status",
                value,
            } => {
                self.draft["status"] = json!(value);
                Ok(Value::Null)
            }
            Command::Checked {
                selector, checked, ..
            } => {
                match selector {
                    "input[id^='subscription_']" => self.draft["paid"] = json!(checked),
                    "input[id^='post_open_']" => self.draft["delayed"] = json!(checked),
                    "#set_translate" if checked => {}
                    _ => return Err("unknown recorded checkbox".into()),
                }
                Ok(Value::Null)
            }
            Command::Click { selectors, .. } => self.click(selectors[0]),
            Command::Wait { .. } => Ok(Value::Null),
            Command::WaitChapter { .. } => self.created(),
            Command::Evaluate {
                script,
                argument,
                frame,
            } => self.evaluate(script, argument, frame.is_some()),
            Command::WaitFor {
                script, argument, ..
            } => Ok(json!(self
                .ads
                .wait(script, &argument, self.current)
                .unwrap_or_else(
                    || self.bodies.get(&self.current) == Some(&argument)
                ))),
            _ => Err("unknown recorded command".into()),
        }
    }
}

pub(super) fn run(
    store: &mut ProjectStore,
    request: &RulateReviewRequest,
    expected: &str,
    now: chrono::NaiveDateTime,
    stop: Arc<AtomicBool>,
) -> Result<(Value, usize)> {
    let (plan, review) = store.review_rulate(request)?;
    review.require(expected)?;
    if plan.items.iter().any(|row| row.remote_id != 0) {
        return Err("recorded lab requires unlinked chapters".into());
    }
    let ids = plan
        .items
        .iter()
        .map(|row| {
            row.index
                .checked_add(8_000_000_000)
                .ok_or("recorded chapter ID overflow")
        })
        .collect::<std::result::Result<std::collections::VecDeque<_>, _>>()?;
    let mut page = Page::new(plan.target.book, plan.target.site_user, ids);
    let mut clock = Clock { stop, seconds: 0.0 };
    let mut progress = Vec::new();
    let policy = PublishPolicy {
        allow_gaps: request.allow_gaps,
        delay_seconds: request.delay_seconds,
        spread_seconds: request.spread_seconds,
    };
    let options = BatchOptions {
        timing: policy,
        ads: store.review_publication_ads(request.account, request.project, request.ads)?,
    };
    let mut result = publish_batch(
        store,
        plan,
        options,
        &mut page,
        &mut clock,
        now,
        |done, _| {
            progress.push(done);
            Ok(())
        },
    )?;
    result["fixture_ads"] = json!(page.ads.saved());
    result["fixture_elapsed"] = json!(clock.seconds);
    result["fixture_progress"] = json!(progress);
    result["fixture_toc_reads"] = json!(page.toc_reads);
    let saved = result["published"].as_u64().unwrap_or(0) as usize;
    Ok((result, saved))
}
