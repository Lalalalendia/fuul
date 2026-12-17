//! One approved bounded plan, one managed browser, stop at the first uncertain item.
use crate::workspace::{rulate_job::request, rulate_session::Session};
use fuul_application_core::{
    browser_runtime::BrowserSession,
    desktop_job_wire::{acknowledge, emit},
    rulate_publishing::{ads::apply_erolate, PublishClock, RulateBrowser},
};
use fuul_storage_core::{project_store::fixture_write::FixtureWriteSession, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{ffi::OsStr, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    consent: String,
    link: i64,
    mode: String,
    projects: Vec<i64>,
    expected: String,
}

fn approved(writer: &FixtureWriteSession, session: &Session, req: &Request) -> Result<Vec<Value>> {
    let plan = writer.review_erolate_ad_batch(session.owner, req.link, &req.mode, &req.projects)?;
    if plan["fingerprint"] != req.expected || plan["site_user"] != session.site_id {
        return Err("Erolate batch review changed".into());
    }
    let tasks = plan["tasks"]
        .as_array()
        .filter(|rows| !rows.is_empty() && rows.len() <= 32)
        .ok_or("no eligible reviewed Erolate tasks")?;
    Ok(tasks.clone())
}

fn current_fingerprint(plan: &Value, task: &Value, site: i64) -> Result<String> {
    if plan["site_user"] != site
        || !plan["tasks"]
            .as_array()
            .is_some_and(|rows| rows.contains(task))
    {
        return Err("reviewed Erolate batch item changed; stop for a new plan".into());
    }
    Ok(plan["fingerprint"]
        .as_str()
        .ok_or("missing current Erolate fingerprint")?
        .to_owned())
}

fn item(
    writer: &mut FixtureWriteSession,
    browser: &mut BrowserSession,
    session: &Session,
    req: &Request,
    task: &Value,
    stop: &dyn Fn() -> bool,
) -> Result<Value> {
    let project = task["project_id"]
        .as_i64()
        .ok_or("missing reviewed project")?;
    let chapter = task["chapter_id"]
        .as_i64()
        .ok_or("missing reviewed chapter")?;
    // Earlier verified items may now be skipped. Never admit new or changed
    // tasks: the complete current task must equal the original approved one.
    let plan = writer.review_erolate_ad_batch(session.owner, req.link, &req.mode, &[project])?;
    let expected = current_fingerprint(&plan, task, session.site_id)?;
    let mut write = writer.prepare_erolate_ad(
        session.owner,
        req.link,
        project,
        chapter,
        &req.mode,
        &expected,
    )?;
    let mut page = RulateBrowser::new(browser.page()?, write.book(), session.site_id, stop)?;
    apply_erolate(&mut page, &mut write)
}

fn execute(
    writer: &mut FixtureWriteSession,
    browser: &mut BrowserSession,
    clock: &mut impl PublishClock,
    session: &Session,
    req: &Request,
    tasks: &[Value],
    stop: &dyn Fn() -> bool,
) -> Result<Value> {
    ordered(
        clock,
        tasks,
        |task| item(writer, browser, session, req, task, stop),
        |saved, result| {
            emit(&json!({
                "event":"erolate_ad_batch_progress","done":saved,"total":tasks.len(),
                "result":result
            }))
        },
    )
}

fn ordered(
    clock: &mut impl PublishClock,
    tasks: &[Value],
    mut apply: impl FnMut(&Value) -> Result<Value>,
    mut progress: impl FnMut(usize, Value) -> Result<()>,
) -> Result<Value> {
    let mut saved = 0;
    for (index, task) in tasks.iter().enumerate() {
        if clock.stopped() || index > 0 && !clock.wait(2.0) {
            return Ok(json!({"status":"STOPPED","saved":saved}));
        }
        match apply(task) {
            Ok(result) => {
                saved += 1;
                progress(saved, result)?;
            }
            Err(_) => {
                return Ok(json!({
                    "status":"REVIEW_REQUIRED","saved":saved,
                    "project":task["project_id"],"chapter":task["chapter_id"]
                }));
            }
        }
    }
    Ok(json!({"status":"FINISHED","saved":saved}))
}

fn terminal(req: &Request, total: usize, result: Value) -> Result<()> {
    emit(&json!({
        "event":"erolate_ad_batch_finished","link":req.link,"fingerprint":req.expected,
        "total":total,"result":result,"worker_closed":true
    }))
}

pub(super) fn run(root: &Path, account: &OsStr, driver: &Path) -> Result<()> {
    let req: Request = request()?;
    if req.consent != "APPLY_REVIEWED_EROLATE_AD_BATCH"
        || req.link <= 0
        || req.projects.is_empty()
        || req.projects.len() > 32
    {
        return Err("explicit Erolate batch consent required".into());
    }
    let first = req.projects[0].to_string();
    let (session, mut writer) = Session::open(root, account, OsStr::new(&first))?;
    let tasks = approved(&writer, &session, &req)?;
    let total = tasks.len();
    if !acknowledge("erolate_ad_batch_admit", 0, total)? {
        return terminal(&req, total, json!({"status":"CANCELLED","saved":0}));
    }
    let result = session.with_browser(driver, |browser, clock, stop| {
        execute(&mut writer, browser, clock, &session, &req, &tasks, stop)
    })?;
    terminal(&req, total, result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct Clock {
        waits: usize,
        stop_at_wait: bool,
    }

    impl PublishClock for Clock {
        fn now(&self) -> f64 {
            self.waits as f64 * 2.0
        }

        fn stopped(&self) -> bool {
            self.stop_at_wait && self.waits > 0
        }

        fn wait(&mut self, seconds: f64) -> bool {
            assert_eq!(seconds, 2.0);
            self.waits += 1;
            !self.stopped()
        }
    }

    #[test]
    fn ordered_batch_stops_after_first_unconfirmed_item_and_never_retries() {
        let tasks: Vec<_> = (1..=4)
            .map(|id| json!({"project_id":5,"chapter_id":id}))
            .collect();
        let mut attempted = Vec::new();
        let mut receipts = Vec::new();
        let result = ordered(
            &mut Clock::default(),
            &tasks,
            |task| {
                let id = task["chapter_id"].as_i64().unwrap();
                attempted.push(id);
                if id == 2 {
                    Err("ambiguous response".into())
                } else {
                    Ok(json!(id))
                }
            },
            |done, result| {
                receipts.push((done, result));
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(attempted, [1, 2]);
        assert_eq!(receipts, [(1, json!(1))]);
        assert_eq!(
            result,
            json!({"status":"REVIEW_REQUIRED","saved":1,"project":5,"chapter":2})
        );
    }

    #[test]
    fn cancellation_during_pacing_does_not_start_next_item() {
        let mut clock = Clock {
            stop_at_wait: true,
            ..Clock::default()
        };
        let mut count = 0;
        let result = ordered(
            &mut clock,
            &[json!(1), json!(2)],
            |_| {
                count += 1;
                Ok(Value::Null)
            },
            |_, _| Ok(()),
        )
        .unwrap();
        assert_eq!(count, 1);
        assert_eq!(result, json!({"status":"STOPPED","saved":1}));
    }

    #[test]
    fn completed_predecessor_does_not_authorize_revised_or_new_item() {
        let task = json!({"chapter_id":2,"project_id":5,"revision":"original","html":"old"});
        let current = json!({"site_user":7,"fingerprint":"current","tasks":[task]});
        assert_eq!(current_fingerprint(&current, &task, 7).unwrap(), "current");
        let mut changed = task.clone();
        changed["html"] = json!("changed");
        assert!(current_fingerprint(&current, &changed, 7).is_err());
        assert!(current_fingerprint(&current, &task, 8).is_err());
        assert!(current_fingerprint(&json!({"site_user":7,"tasks":[]}), &task, 7).is_err());
    }
}
