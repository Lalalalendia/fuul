//! Real Rulate typed contract driven through the loopback Playwright worker.
//! Logical URLs exist only inside this test adapter; never navigate there.
use super::{flow, Command, RulatePage};
use crate::browser_runtime::CandidateWorker;
use fuul_storage_core::project_store::publishing::PublicationTarget;
use serde_json::{json, Value};
use std::path::PathBuf;

type Result<T> = std::result::Result<T, String>;

struct FixturePage {
    worker: CandidateWorker,
    logical_url: String,
}

impl FixturePage {
    fn request(&mut self, action: &str, value: Value) -> Result<Value> {
        self.worker.fixture_command(json!({
            "op":"publication_fixture","site":"rulate","action":action,"value":value
        }))
    }

    fn set(&mut self, action: &str, value: Value) -> Result<Value> {
        if self.request(action, value.clone())? != value {
            return Err("Rulate fixture readback mismatch".into());
        }
        Ok(Value::Null)
    }
}

impl RulatePage for FixturePage {
    fn perform(&mut self, command: Command<'_>) -> Result<Value> {
        match command {
            Command::Navigate { url, .. } => {
                if !matches!(
                    url,
                    "https://tl.rulate.ru/book/333" | "https://tl.rulate.ru/book/333/45/edit"
                ) {
                    return Err("unknown logical fixture URL".into());
                }
                self.logical_url.clear();
                if self.request("open", Value::Null)? != "/rulate-fixture" {
                    return Err("fixture navigation not confirmed".into());
                }
                self.logical_url = url.into();
                Ok(Value::Null)
            }
            Command::CurrentUrl => Ok(json!(self.logical_url)),
            Command::AccountId => self.request("identity", Value::Null),
            Command::Visible { selectors }
                if selectors == ["a[href*='logout']", "a:has-text('Выйти')"] =>
            {
                self.request("logout_visible", Value::Null)
            }
            Command::Wait {
                selector: "#Chapter_title",
                state: "visible",
                ..
            } => {
                if self.request("title_visible", Value::Null)? != true {
                    return Err("fixture title missing".into());
                }
                Ok(Value::Null)
            }
            Command::Fill {
                selector: "#Chapter_title",
                value,
            } => self.set("title", json!(value)),
            Command::Select {
                selector: "#Chapter_status",
                value,
            } => self.set("status", json!(value)),
            Command::Checked {
                selector, checked, ..
            } if matches!(
                selector,
                "input[id^='subscription_']" | "input[id^='post_open_']"
            ) =>
            {
                let action = if selector == "input[id^='subscription_']" {
                    "paid"
                } else {
                    "delayed"
                };
                self.set(action, json!(checked))
            }
            Command::Evaluate {
                script: flow::SETTINGS,
                argument: Value::Null,
                frame: None,
            } => self.request("settings", Value::Null),
            _ => Err("fixture command unsupported; publication disabled".into()),
        }
    }
}

#[test]
#[ignore = "requires disposable loopback browser fixture"]
fn playwright_publication_rulate_contract() {
    let binary = PathBuf::from(std::env::var_os("FUUL_FIXTURE_WORKER").unwrap());
    let origin = std::env::var("FUUL_FIXTURE_ORIGIN").unwrap();
    let mut page = FixturePage {
        worker: CandidateWorker::launch(&binary, &origin).unwrap(),
        logical_url: String::new(),
    };
    let mut target = PublicationTarget {
        project: 2,
        source: 3,
        account: 1,
        site_user: 111,
        book: 333,
        book_url: "https://tl.rulate.ru/book/333".into(),
    };
    flow::authenticate(&mut page, &target).unwrap();
    target.site_user = 112;
    assert!(flow::authenticate(&mut page, &target).is_err());
    target.site_user = 111;
    flow::authenticate(&mut page, &target).unwrap();
    let form = flow::Form {
        title: "Existing chapter",
        paid: true,
        delayed: false,
    };
    flow::verify_metadata(&mut page, &target, &form, 45).unwrap();
    page.perform(Command::Fill {
        selector: "#Chapter_title",
        value: "Локальная глава 林月",
    })
    .unwrap();
    page.perform(Command::Select {
        selector: "#Chapter_status",
        value: "1",
    })
    .unwrap();
    for (selector, checked) in [
        ("input[id^='subscription_']", false),
        ("input[id^='post_open_']", true),
    ] {
        page.perform(Command::Checked {
            selector,
            checked,
            required: true,
        })
        .unwrap();
    }
    let expected = json!({
        "title":"Локальная глава 林月","status":"1","paid":false,"delayed":true
    });
    assert_eq!(page.request("settings", Value::Null).unwrap(), expected);
    assert!(page
        .perform(Command::Click {
            selectors: &["button[type='submit']"],
            javascript: false,
            timeout_ms: 100,
        })
        .is_err());
    assert_eq!(page.request("settings", Value::Null).unwrap(), expected);
    assert!(page
        .perform(Command::Navigate {
            url: "https://tl.rulate.ru/book/334",
            wait: "domcontentloaded",
            timeout_ms: 100,
        })
        .is_err());
    page.worker.close().unwrap();
    println!(
        "PASS Rulate typed authentication, metadata readback, controls and no-submit boundary"
    );
}
