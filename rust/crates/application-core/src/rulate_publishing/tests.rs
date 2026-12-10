use super::{
    browser::{chapter_id, Command, RulatePage},
    flow::{self, Form},
    upload,
};
use fuul_storage_core::project_store::publishing::PublicationTarget;
use serde_json::{json, Value};
use std::collections::VecDeque;

const BODY: &str = "<p>Достаточно длинный проверенный текст главы.</p>";

struct Recorded {
    url: String,
    receipt: String,
    account: i64,
    calls: Vec<String>,
    saved: VecDeque<bool>,
    metadata: Value,
}

impl Recorded {
    fn new() -> Self {
        Self {
            url: String::new(),
            receipt: "https://tl.rulate.ru/book/333/45".into(),
            account: 111,
            calls: Vec::new(),
            saved: VecDeque::new(),
            metadata: json!({"title":"Глава 1","status":"3","paid":true,"delayed":false}),
        }
    }
}

impl RulatePage for Recorded {
    fn perform(&mut self, command: Command<'_>) -> std::result::Result<Value, String> {
        match command {
            Command::Navigate { url, .. } => {
                self.url = url.into();
                self.calls.push(url.into());
            }
            Command::CurrentUrl => return Ok(json!(self.url)),
            Command::AccountId => return Ok(json!(self.account)),
            Command::Visible { selectors } => return Ok(json!(selectors[0].contains("logout"))),
            Command::Fill { selector, value } => self.calls.push(format!("{selector}={value}")),
            Command::Select { selector, value } => self.calls.push(format!("{selector}={value}")),
            Command::Checked {
                selector, checked, ..
            } => self.calls.push(format!("{selector}={checked}")),
            Command::Click { selectors, .. } => self.calls.push(selectors[0].into()),
            Command::Wait { selector, .. } => self.calls.push(format!("wait {selector}")),
            Command::WaitChapter { .. } => {
                self.url = self.receipt.clone();
                return Ok(json!(self.receipt));
            }
            Command::Evaluate {
                script,
                argument,
                frame,
            } => {
                if frame.is_some() {
                    assert_eq!(argument, BODY);
                    assert!(script.contains("editable.innerHTML = html"));
                    self.calls.push("insert".into());
                } else if script.contains("title.value.trim()") {
                    return Ok(self.metadata.clone());
                } else {
                    assert!(script.contains("el.value = 'a'"));
                    self.calls.push("source placeholder".into());
                }
                return Ok(json!(true));
            }
            Command::WaitFor {
                script, argument, ..
            } => {
                assert_eq!(argument, BODY);
                assert!(script.contains("normalize(el.textContent) === expected"));
                return Ok(json!(self.saved.pop_front().expect("recorded save proof")));
            }
        }
        Ok(Value::Null)
    }
}

fn target() -> PublicationTarget {
    PublicationTarget {
        project: 2,
        source: 3,
        account: 1,
        site_user: 111,
        book: 333,
        book_url: "https://tl.rulate.ru/book/333".into(),
    }
}

#[test]
fn create_uses_exact_book_and_form_then_positive_receipt() {
    let mut page = Recorded::new();
    let target = target();
    let form = Form {
        title: "Глава 1",
        paid: true,
        delayed: false,
    };
    flow::authenticate(&mut page, &target).unwrap();
    assert_eq!(flow::create(&mut page, &target, &form).unwrap(), 45);
    assert!(page.calls.contains(&"#Chapter_title=Глава 1".into()));
    assert!(page.calls.contains(&"#Chapter_status=3".into()));
    assert!(page
        .calls
        .contains(&"input[id^='subscription_']=true".into()));
    assert!(page.calls.contains(&"source placeholder".into()));
    assert!(page.calls.contains(&"#set_translate=true".into()));
    flow::verify_metadata(&mut page, &target, &form, 45).unwrap();
    page.metadata["paid"] = json!(false);
    assert!(flow::verify_metadata(&mut page, &target, &form, 45).is_err());
    page.receipt = "https://tl.rulate.ru/book/444/45".into();
    assert!(flow::create(&mut page, &target, &form).is_err());
    assert_eq!(chapter_id("https://evil.test/book/333/45", 333), None);
    assert_eq!(
        chapter_id("https://tl.rulate.ru/book/333/45/edit", 333),
        None
    );
    page.account = 222;
    assert!(flow::authenticate(&mut page, &target).is_err());
}

#[test]
fn saved_body_resumes_without_edit_and_missing_proof_retries_twice() {
    let mut page = Recorded::new();
    page.saved.push_back(true);
    upload::save(&mut page, &target(), 45, BODY).unwrap();
    assert!(!page.calls.contains(&"insert".into()));
    page.calls.clear();
    page.saved.extend([false, false, true]);
    upload::save(&mut page, &target(), 45, BODY).unwrap();
    assert_eq!(
        page.calls
            .iter()
            .filter(|s| s.as_str() == "#sendTranslate")
            .count(),
        2
    );
    page.calls.clear();
    page.saved.extend([false, false, false]);
    assert!(upload::save(&mut page, &target(), 45, BODY).is_err());
    assert_eq!(
        page.calls
            .iter()
            .filter(|s| s.as_str() == "#sendTranslate")
            .count(),
        2
    );
}
