use super::metadata;
use serde_json::json;

#[test]
fn remote_settings_must_survive_replacement() {
    let before = json!({"title":"old","status":"3","paid":true,"delayed":true,"schedule":[["post_open_1","date","text","2027-01-01",null]]});
    let mut after = before.clone();
    after["title"] = json!("new");
    assert!(metadata::verify(&before, &after, "new").is_ok());
    after["paid"] = json!(false);
    assert!(metadata::verify(&before, &after, "new").is_err());
    after = before.clone();
    after["title"] = json!("new");
    after["schedule"] = json!([]);
    assert!(metadata::verify(&before, &after, "new").is_err());
}

#[test]
fn old_remote_body_guard_requires_exact_identity_and_positive_proof() {
    use crate::rulate_publishing::{Command, RulatePage};
    use fuul_storage_core::project_store::publishing::PublicationTarget;
    use serde_json::Value;

    struct Page {
        account: i64,
        proof: bool,
        evaluations: usize,
    }
    impl RulatePage for Page {
        fn perform(&mut self, command: Command<'_>) -> Result<Value, String> {
            match command {
                Command::Navigate { url, .. } if url == "https://tl.rulate.ru/book/333/45" => {
                    Ok(Value::Null)
                }
                Command::CurrentUrl => Ok(json!("https://tl.rulate.ru/book/333/45")),
                Command::AccountId => Ok(json!(self.account)),
                Command::Evaluate {
                    script, argument, ..
                } if script.contains("blocks.length!==1") && argument == "<p>Old</p>" => {
                    self.evaluations += 1;
                    Ok(json!(self.proof))
                }
                _ => Err("unexpected mutation or proof".into()),
            }
        }
    }
    let target = PublicationTarget {
        project: 2,
        source: 0,
        account: 1,
        site_user: 111,
        book: 333,
        book_url: "https://tl.rulate.ru/book/333".into(),
    };
    let mut page = Page {
        account: 111,
        proof: true,
        evaluations: 0,
    };
    super::text::guard_old(&mut page, &target, 45, "<p>Old</p>").unwrap();
    page.proof = false;
    assert!(super::text::guard_old(&mut page, &target, 45, "<p>Old</p>").is_err());
    page.account = 222;
    assert!(super::text::guard_old(&mut page, &target, 45, "<p>Old</p>").is_err());
    assert_eq!(page.evaluations, 2);
}
