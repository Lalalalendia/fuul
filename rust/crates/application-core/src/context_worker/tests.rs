mod fixture;
mod preflight;
mod recovery;

use self::fixture::Fixture;
use super::{run, ContextRequest, Sender};
use crate::{types::Result, Execution, KeyLease, Request};
use fuul_provider_core::transport::{Attempt, Cancellation};
use fuul_storage_core::queue::{
    context_tasks::{load_chapter_context, ContextRules},
    Requeue,
};
use serde_json::{json, Value};
use std::fs;

struct Recorded {
    expected: &'static str,
    excluded: Option<&'static str>,
    raw: Option<&'static str>,
}

impl Sender for Recorded {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        assert_eq!(request.role, "semantic_preflight");
        assert_eq!(request.settings["allow_incomplete"], false);
        let prompt = request.settings["prompt"].as_str().unwrap();
        assert!(prompt.contains(self.expected));
        if let Some(excluded) = self.excluded {
            assert!(!prompt.contains(excluded));
        }
        let raw = self.raw.take().expect("unexpected paid request");
        lease
            .execute_with(request, move |_| async move {
                Ok(Attempt {
                    http_status: Some(200),
                    auth_verified: true,
                    outcome: json!({"status":"ok","text":raw}),
                })
            })
            .await
    }
}

#[tokio::test]
async fn incomplete_response_persists_first_chapter_and_only_retries_missing() {
    let f = Fixture::new();
    let queue = f.queue();
    let epub = f.epub();
    let glossary = vec![(
        "林月".into(),
        json!({"rus":"Линь Юэ","note":"персонаж; мужчина"}),
    )];
    let authority = json!({"status":"READY"});
    let versions = vec![];
    let rules = ContextRules {
        project: &f.0,
        epub: &epub,
        glossary: &glossary,
        versions: &versions,
        authority: &authority,
        advisory_limit: 24,
    };
    let session = f.session();
    let lease = session.lease_key().unwrap().unwrap();
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let settings = json!({"stream":false});
    let input = || ContextRequest {
        task: "batch",
        worker: "worker",
        request: Request {
            model_id: "m",
            settings: &settings,
            role: "translation",
            cancel: &cancel,
            drain: &drain,
        },
        rules,
        allow_provider: true,
        now: 1.0,
    };
    queue.claim("worker").unwrap().unwrap();
    let mut first = Recorded {
        expected: "OEBPS/one.xhtml",
        excluded: None,
        raw: Some(
            r#"{"c0":{"summary":"first","active_entities":[{"source_name":"林月","gender_or_grammar":"женщина"}]}}"#,
        ),
    };
    let result = run(&lease, &queue, input(), &mut first).await.unwrap();
    assert_eq!(result["status"], "CONTEXT_INCOMPLETE");
    assert_eq!(result["missing"], json!(["c1"]));
    assert_eq!(result["conflicts"], 1);
    assert_eq!(
        load_chapter_context(&f.0, "OEBPS/one.xhtml")
            .unwrap()
            .unwrap()["summary"],
        "first"
    );
    queue
        .requeue(
            "batch",
            "worker",
            Requeue::Retry,
            None,
            Some("VALIDATION"),
            2.0,
        )
        .unwrap();
    queue.claim("worker").unwrap().unwrap();
    let mut second = Recorded {
        expected: "OEBPS/two.xhtml",
        excluded: Some("OEBPS/one.xhtml"),
        raw: Some(r#"{"c1":{"summary":"second"}}"#),
    };
    let result = run(&lease, &queue, input(), &mut second).await.unwrap();
    assert_eq!(result["status"], "CONTEXT_SETTLED");
    assert_eq!(result["cached"], 1);
    assert_eq!(
        session
            .ledger
            .timestamps("synthetic-key", "m")
            .unwrap()
            .len(),
        2
    );
    let registry: Value =
        serde_json::from_slice(&fs::read(f.0.join("chapter_context_conflicts.json")).unwrap())
            .unwrap();
    assert_eq!(registry["chapters"]["OEBPS/one.xhtml"]["conflict_count"], 1);
    assert_eq!(registry["chapters"]["OEBPS/two.xhtml"]["conflict_count"], 0);
}
