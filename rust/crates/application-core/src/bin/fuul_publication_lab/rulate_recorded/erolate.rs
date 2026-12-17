//! Explicit recorded-only Erolate acceptance, using the real AdWrite and editor.
//! The disposable copy must also carry the publication lab marker.
use super::{Page, PageResult};
use crate::cli::Args;
use fuul_application_core::rulate_publishing::{
    ads::{apply_erolate, reconcile_erolate},
    Command, RulatePage,
};
use fuul_storage_core::{
    open_read_only,
    project_store::{erolate::AdWrite, fixture_write::FixtureWriteSession},
    Result,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{path::PathBuf, time::SystemTime};

const BODY: &str = "<p>Recorded chapter text must remain unchanged.</p>";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Request {
    consent: String,
    scenario: String,
    link: i64,
    chapter: i64,
    mode: Option<String>,
    expected: Option<String>,
    initial_notice: Option<String>,
}

impl Request {
    fn validate(&self) -> Result<()> {
        if self.consent != "RUN_RECORDED_EROLATE_ONLY"
            || self.link <= 0
            || self.chapter <= 0
            || self.initial_notice.as_ref().is_some_and(|s| s.len() > 64 * 1024)
        {
            return Err("invalid recorded Erolate request".into());
        }
        match self.scenario.as_str() {
            "reconcile" | "reconcile_changed_body" => {
                if self.mode.is_some() || self.expected.is_some() || self.initial_notice.is_none() {
                    return Err("recorded reconciliation requires retained fixture notice only".into());
                }
            }
            "apply" | "lost_reply" | "changed_body" | "wrong_account" => {
                if self.mode.is_none() || self.expected.is_none() {
                    return Err("recorded execution requires the reviewed plan".into());
                }
            }
            _ => return Err("unknown recorded Erolate scenario".into()),
        }
        Ok(())
    }

    fn recovery(&self) -> bool {
        self.scenario.starts_with("reconcile")
    }
}

struct Recorded {
    page: Page,
    ledger: PathBuf,
    link: i64,
    project: i64,
    chapter: i64,
    scenario: String,
    editor_calls: usize,
    saves: usize,
}

impl Recorded {
    fn new(args: &Args, req: &Request, write: &AdWrite<'_>) -> Self {
        let account = if req.scenario == "wrong_account" {
            write.site_user().saturating_add(1)
        } else {
            write.site_user()
        };
        let mut page = Page::new(write.book(), account, Default::default());
        page.rows.insert(req.chapter, json!({"title":"Recorded"}));
        page.bodies.insert(
            req.chapter,
            json!(if req.scenario == "reconcile_changed_body" {
                "<p>Independently altered recorded chapter.</p>"
            } else {
                BODY
            }),
        );
        if let Some(html) = &req.initial_notice {
            page.ads.seed_notice(req.chapter, html.clone());
        }
        Self {
            page,
            ledger: args.root.join("erolate.sqlite3"),
            link: req.link,
            project: args.project,
            chapter: req.chapter,
            scenario: req.scenario.clone(),
            editor_calls: 0,
            saves: 0,
        }
    }

    fn require_committed_intent(&self) -> std::result::Result<(), String> {
        let db = open_read_only(&self.ledger).map_err(|e| e.to_string())?;
        let count: i64 = db
            .query_row(
                "SELECT COUNT(*) FROM erolate_native_ad_intents i
                 JOIN erolate_ad_log a ON a.project_id=i.project_id
                 AND a.rulate_chapter_id=i.chapter_id
                 WHERE a.link_id=?1 AND i.project_id=?2 AND i.chapter_id=?3 AND a.status='review'",
                [self.link, self.project, self.chapter],
                |r| r.get(0),
            )
            .map_err(|e| e.to_string())?;
        if count != 1 {
            return Err("recorded editor observed no committed intent".into());
        }
        Ok(())
    }
}

impl RulatePage for Recorded {
    fn perform(&mut self, command: Command<'_>) -> PageResult {
        let (mutation, save) = match &command {
            Command::Evaluate {
                script, argument, ..
            } => (
                script.contains("JSON.stringify(contents)")
                    || script.contains("const candidates=Array.from")
                    || script.contains("field.value=html"),
                script.contains("const candidates=Array.from")
                    && argument["selector"] == "#sendTranslate",
            ),
            Command::Click { .. }
            | Command::Fill { .. }
            | Command::Select { .. }
            | Command::Checked { .. } => (true, false),
            _ => (false, false),
        };
        if mutation {
            if self.scenario.starts_with("reconcile") {
                return Err("recorded reconciliation attempted an editor mutation".into());
            }
            self.require_committed_intent()?;
            self.editor_calls += 1;
        }
        let result = self.page.perform(command)?;
        if save {
            self.saves += 1;
            if self.scenario == "changed_body" {
                self.page
                    .bodies
                    .insert(self.chapter, json!("<p>Altered after send.</p>"));
            }
            if self.scenario == "lost_reply" {
                return Err("recorded response lost after successful remote save".into());
            }
        }
        Ok(result)
    }
}

fn execute(args: &Args, req: &Request, write: &mut AdWrite<'_>) -> Value {
    let mut page = Recorded::new(args, req, write);
    let result = if req.recovery() {
        reconcile_erolate(&mut page, write)
    } else {
        apply_erolate(&mut page, write)
    };
    let diagnostic = result.as_ref().err().map(ToString::to_string);
    json!({
        "status":if result.is_ok() {"VERIFIED"} else {"REVIEW_REQUIRED"},
        "diagnostic":diagnostic,
        "result":result.ok(),"fixture_notice":page.page.ads.saved().get(&req.chapter),
        "fixture_body":page.page.bodies.get(&req.chapter),
        "fixture_editor_calls":page.editor_calls,"fixture_saves":page.saves,
        "transport":"recorded","remote_requests":0,"production_authority":false
    })
}

pub(crate) fn run(args: &Args, req: Request) -> Result<Value> {
    req.validate()?;
    FixtureWriteSession::check_recorded_publication(&args.root)?;
    let timestamp = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(&args.root, &timestamp)?;
    writer.recorded_publication_store()?;
    let mut write = if req.recovery() {
        writer.recover_erolate_ad(args.owner, req.link, args.project, req.chapter)?
    } else {
        writer.prepare_erolate_ad(
            args.owner,
            req.link,
            args.project,
            req.chapter,
            req.mode.as_deref().ok_or("missing recorded mode")?,
            req.expected.as_deref().ok_or("missing recorded fingerprint")?,
        )?
    };
    Ok(execute(args, &req, &mut write))
}
