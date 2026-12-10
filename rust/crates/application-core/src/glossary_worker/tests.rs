use super::{run, CanonizationContext, GlossaryRequest, Sender};
use crate::{types::Result, Execution, KeyLease, Request, Session};
use fuul_provider_core::{
    network::Config,
    transport::{Attempt, Cancellation},
};
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf, Option<Session>);

impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-glossary-executor-{}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        let session = Session::open(
            json!({"models":{"test":{"id":"m","rpd":20,"rpm":0,"max_output_tokens":8192}}}),
            &json!({}),
            vec!["synthetic-key".into()],
            &root.join("rpd.sqlite"),
            Config::new(2, 0.0),
        )
        .unwrap();
        Self(root, Some(session))
    }

    fn session(&self) -> &Session {
        self.1.as_ref().unwrap()
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        self.1.take();
        if let Err(error) = fs::remove_dir_all(&self.0) {
            if !std::thread::panicking() {
                panic!("fixture cleanup: {error}");
            }
        }
    }
}

struct Recorded(Option<Value>);

impl Sender for Recorded {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        assert_eq!(request.role, "glossary");
        assert_eq!(request.settings["allow_incomplete"], false);
        assert_eq!(request.settings["system_instruction"], "Glossary only");
        assert!(request.settings["prompt"]
            .as_str()
            .unwrap()
            .contains("林月"));
        lease
            .execute_with(request, |_| {
                let outcome = self.0.take().expect("unexpected provider start");
                async move {
                    Ok(Attempt {
                        http_status: Some(200),
                        auth_verified: true,
                        outcome,
                    })
                }
            })
            .await
    }
}

#[tokio::test]
async fn canonical_reply_charges_once_and_commits_only_the_owned_task() {
    let fixture = Fixture::new();
    let queue = Queue::new().unwrap();
    queue
        .add(
            "canon",
            &json!(["glossary_batch_task","",["one.xhtml"],{"phase":"canonization",
            "candidates":[{"original":"林月","type":"person","evidence":"林月走进城。","chapter_path":"one.xhtml"}]}]),
            0,
            0.0,
        )
        .unwrap();
    queue.claim("worker").unwrap().unwrap();
    let lease = fixture.session().lease_key().unwrap().unwrap();
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let request_settings = json!({"stream":false,"max_output_tokens":4096});
    let prompt_settings = json!({"system_instruction":"Glossary only"});
    let input = GlossaryRequest {
        task: "canon",
        worker: "worker",
        request: Request {
            model_id: "m",
            settings: &request_settings,
            role: "translation",
            cancel: &cancel,
            drain: &drain,
        },
        prompt_settings: &prompt_settings,
        use_system_instruction: true,
        force_accept: false,
        canonization_batch_size: 50,
        canonization_context: Some(CanonizationContext {
            formatted: "",
            filtered_count: 0,
        }),
    };
    let mut recorded = Recorded(Some(json!({"status":"ok",
        "text":r#"{"林月":{"rus":"Линь Юэ","note":"имя"}}"#})));
    let report = run(&lease, &queue, input, &mut recorded)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(report.status(), "GLOSSARY_REPLY_READY");
    assert_eq!(report.persist(&queue, 1.0).unwrap()["stats"]["new"], 1);
    assert_eq!(
        report.persist(&queue, 2.0).unwrap()["status"],
        "STALE_OWNER"
    );
    assert_eq!(queue.glossary_rows("supplement", false).unwrap().len(), 1);
    assert_eq!(
        fixture
            .session()
            .ledger
            .timestamps("synthetic-key", "m")
            .unwrap()
            .len(),
        1
    );
}
