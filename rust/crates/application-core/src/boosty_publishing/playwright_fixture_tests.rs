//! Actual Boosty prepare_only workflow backed by a disposable Playwright form.
use super::{prepare_only, Access, BoostyPage, Control, FormIdentity, FormSnapshot, Receipt};
use crate::browser_runtime::CandidateWorker;
use chrono::NaiveDateTime;
use serde_json::{json, Value};
use std::{cell::Cell, path::PathBuf};

type Result<T> = std::result::Result<T, String>;

struct Clock(Cell<bool>);
impl Control for Clock {
    fn stopped(&self) -> bool {
        self.0.get()
    }

    fn local_now(&self) -> NaiveDateTime {
        date("2027-01-09T18:00").unwrap()
    }
}

fn date(raw: &str) -> Result<NaiveDateTime> {
    NaiveDateTime::parse_from_str(raw, "%Y-%m-%dT%H:%M").map_err(|_| "invalid fixture date".into())
}

struct FixturePage {
    worker: CandidateWorker,
    opened: bool,
}

impl FixturePage {
    fn request(&mut self, action: &str, value: Value) -> Result<Value> {
        self.worker.fixture_command(json!({
            "op":"publication_fixture","site":"boosty","action":action,"value":value
        }))
    }

    fn set(&mut self, action: &str, value: &str) -> Result<()> {
        if self.request(action, json!(value))? != value {
            return Err("Boosty fixture readback mismatch".into());
        }
        Ok(())
    }
}

fn field<'a>(value: &'a Value, key: &str) -> Result<&'a str> {
    value[key]
        .as_str()
        .ok_or_else(|| "invalid fixture field".into())
}

fn identity(value: &Value) -> Result<FormIdentity> {
    let creator = field(value, "creator")?;
    Ok(FormIdentity {
        // This URL is a logical fixture identity, not a browser destination.
        url: format!("https://boosty.to/{creator}/new-post"),
        creator: creator.to_owned(),
        authenticated: value["authenticated"] == true,
    })
}

impl BoostyPage for FixturePage {
    fn open_form(&mut self, creator: &str) -> Result<FormIdentity> {
        if self.opened || creator != "owner" {
            return Err("fixture creator mismatch or reopen".into());
        }
        if self.request("open", Value::Null)? != "/boosty-fixture" {
            return Err("fixture form not confirmed".into());
        }
        self.opened = true;
        identity(&self.request("identity", Value::Null)?)
    }

    fn title_limit(&mut self) -> Result<Option<usize>> {
        let value = self.request("title_limit", Value::Null)?;
        Ok(value.as_u64().map(|n| n as usize))
    }

    fn set_title(&mut self, title: &str) -> Result<String> {
        self.request("title", json!(title))?
            .as_str()
            .map(str::to_owned)
            .ok_or_else(|| "title readback unavailable".into())
    }

    fn set_access(&mut self, access: Access) -> Result<()> {
        if access.requires_one_time_price() {
            return Err("fixture one-time price unsupported".into());
        }
        self.set("access", access.storage_key())
    }

    fn set_tag(&mut self, tag: &str) -> Result<()> {
        self.set("tag", tag)
    }

    fn set_level(&mut self, level: &str) -> Result<()> {
        self.set("level", level)
    }

    fn set_schedule(&mut self, target: NaiveDateTime) -> Result<()> {
        self.set("schedule", &target.format("%Y-%m-%dT%H:%M").to_string())
    }

    fn set_body(&mut self, lines: &[String], control: &dyn Control) -> Result<()> {
        let snapshot = self.request("snapshot", Value::Null)?;
        if snapshot["blocks"] != json!([""]) {
            return Err("fixture editor is not empty".into());
        }
        for (index, line) in lines.iter().enumerate() {
            if control.stopped() {
                return Err("fixture cancelled".into());
            }
            let value = self.worker.fixture_command(json!({
                "op":"publication_fixture","site":"boosty","action":"paragraph",
                "index":index,"value":line
            }))?;
            if value.as_u64() != Some(index as u64 + 1) {
                return Err("fixture paragraph not confirmed".into());
            }
        }
        Ok(())
    }

    fn snapshot(&mut self) -> Result<FormSnapshot> {
        let value = self.request("snapshot", Value::Null)?;
        let blocks = serde_json::from_value(value["blocks"].clone())
            .map_err(|_| "invalid fixture blocks")?;
        Ok(FormSnapshot {
            identity: identity(&value)?,
            title: field(&value, "title")?.to_owned(),
            blocks,
            access: Access::from_storage(field(&value, "access")?)?,
            level: value["level"].as_str().map(str::to_owned),
            scheduled_at: Some(date(field(&value, "schedule")?)?),
            submit_ready: value["ready"] == true,
        })
    }

    fn submit(&mut self) -> Result<()> {
        Err("local fixture never submits".into())
    }

    fn receipt(&mut self) -> Result<Receipt> {
        Err("local fixture never creates posts".into())
    }
}

fn row(access: &str) -> Value {
    let body = "Глава 1\n\n林月 🐼";
    json!({
        "id":17,"title":"Книга 🐼(17)","body_text":body,"char_count":body.chars().count(),
        "access_mode":access,
        "subscription_level_id":if access=="subscribers" {json!(3)} else {Value::Null},
        "subscription_level_name":"Premium","scheduled_at":"2027-01-10T18:00"
    })
}

#[test]
#[ignore = "requires disposable loopback browser fixture"]
fn playwright_publication_boosty_contract() {
    let binary = PathBuf::from(std::env::var_os("FUUL_FIXTURE_WORKER").unwrap());
    let origin = std::env::var("FUUL_FIXTURE_ORIGIN").unwrap();
    let clock = Clock(Cell::new(false));
    for access in ["public", "subscribers"] {
        let mut page = FixturePage {
            worker: CandidateWorker::launch(&binary, &origin).unwrap(),
            opened: false,
        };
        assert!(prepare_only(&mut page, &clock, "owner", &row("once")).is_err());
        assert!(!page.opened);
        clock.0.set(true);
        assert!(prepare_only(&mut page, &clock, "owner", &row(access)).is_err());
        assert!(!page.opened);
        clock.0.set(false);
        assert!(prepare_only(&mut page, &clock, "other", &row(access)).is_err());
        assert!(!page.opened);
        let prepared = prepare_only(&mut page, &clock, "owner", &row(access)).unwrap();
        assert_eq!(prepared.blocks, ["Глава 1", "", "林月 🐼"]);
        assert_eq!(prepared.access.storage_key(), access);
        assert_eq!(
            prepared.scheduled_at,
            Some(date("2027-01-10T18:00").unwrap())
        );
        assert_eq!(
            page.request("snapshot", Value::Null).unwrap()["tag"],
            "Книга 🐼"
        );
        assert!(page.submit().is_err());
        assert!(page.receipt().is_err());
        assert!(page.set_body(&["Replacement".into()], &clock).is_err());
        page.worker.close().unwrap();
    }
    println!("PASS Boosty actual prepare_only for public/subscriber, blank paragraphs, schedule and no-submit");
}
