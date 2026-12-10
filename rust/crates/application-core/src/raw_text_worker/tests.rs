mod fixture;
mod recovery;

use super::{run, RawTextRequest, Sender};
use crate::{types::Result, Execution, KeyLease, Request};
use fixture::Fixture;
use fuul_provider_core::transport::{Attempt, Cancellation};
use serde_json::{json, Value};

struct Recorded {
    outcome: Value,
    prompt: &'static str,
}

impl Sender for Recorded {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        assert_eq!(request.settings["prompt"], self.prompt);
        assert!(request.settings["system_instruction"].is_null());
        assert_eq!(request.settings["allow_incomplete"], true);
        assert_eq!(request.role, "translation");
        let outcome = self.outcome.take();
        assert!(outcome.is_object());
        lease
            .execute_with(request, move |_| async move {
                Ok(Attempt {
                    http_status: Some(200),
                    auth_verified: true,
                    outcome,
                })
            })
            .await
    }
}

#[tokio::test]
async fn raw_custom_prompt_and_partial_result_are_retained_without_chapter_registration() {
    let f = Fixture::new();
    let queue = f.queue();
    let settings = f.settings();
    queue
        .bind_raw_text_session(&settings.scope(&f.config()).unwrap())
        .unwrap();
    queue.claim("worker").unwrap().unwrap();
    let session = f.session();
    let lease = session.lease_key().unwrap().unwrap();
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let mut recorded = Recorded {
        outcome: json!({"status":"error","kind":"PARTIAL_GENERATION",
        "partial_text":"<p>Линь Юэ</p><p>Обрыв"}),
        prompt: "Переведи: 林月",
    };
    let input = RawTextRequest {
        task: "raw",
        worker: "worker",
        request: Request {
            model_id: "m",
            settings: &settings.request,
            role: "translation",
            cancel: &cancel,
            drain: &drain,
        },
        prompt: &settings.prompt,
        allow_provider: true,
    };
    let result = run(&lease, &queue, input, &mut recorded).await.unwrap();
    assert_eq!(result["status"], "RAW_TEXT_SETTLED");
    let rows = queue.raw_text_results().unwrap();
    assert_eq!(rows[0]["html"], "<p>Линь Юэ</p>");
    assert_eq!(rows[0]["partial"], true);
    assert_eq!(
        session
            .ledger
            .timestamps("synthetic-key", "m")
            .unwrap()
            .len(),
        1
    );
    assert!(!f.0.join("translation_map.json").exists());
    assert_eq!(queue.session_work().unwrap()["tasks"]["completed"], 1);
}
