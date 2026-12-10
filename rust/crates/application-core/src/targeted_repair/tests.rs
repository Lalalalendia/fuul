use super::{generate, verify, Sender};
use crate::{
    types::{Error, Result},
    Execution, KeyLease, Request, Session,
};
use fuul_provider_core::{
    network::Config,
    transport::{Attempt, Cancellation},
};
use fuul_source_core::epub_batch::BatchGlossary;
use fuul_storage_core::quality_store::{QualityStore, Revision};
use serde_json::{json, Value};
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture {
    session: Option<Session>,
    store: Option<QualityStore>,
    root: PathBuf,
    revision: i64,
    settings: Value,
    cancel: Cancellation,
    drain: Cancellation,
}

impl Fixture {
    fn new(rpd: i64) -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-repair-{}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        let session = Session::open(
            json!({"models":{"test":{"id":"m","rpd":rpd,"rpm":0,"max_output_tokens":8192}}}),
            &json!({}),
            vec!["synthetic-key".into()],
            &root.join("rpd.sqlite"),
            Config::new(2, 0.0),
        )
        .unwrap();
        let mut store = QualityStore::open(&root).unwrap();
        let source = "<body><p>他没有开门。</p><p>她离开了。</p></body>";
        let translated = "<body><p>Он открыл дверь.</p><p>Она ушла.</p></body>";
        let registered = store.register_source("one.xhtml", source, 1.0).unwrap();
        let edges=registered.units.iter().filter(|u|!u["translation_order"].is_null())
            .zip(["Он открыл дверь.","Она ушла."]).enumerate().map(|(i,(u,text))|json!({
                "source_unit_id":u["source_unit_id"],"source_text":u["source_text"],"target_slot_id":format!("S{i}"),
                "target_fragment_id":format!("F{i}"),"translated_text":text,"alignment_kind":"EXACT",
                "target_dom_path":format!("/body/p[{i}]/text()[0]")})).collect::<Vec<_>>();
        let revision = store
            .record_revision(Revision {
                original_path: "one.xhtml",
                source,
                translated,
                suffix: "_ru.xhtml",
                provider: Some("Gemini"),
                document: Some(&registered.document_id),
                provenance: &edges,
                quality_status: "review_required",
                now: 2.0,
            })
            .unwrap();
        store.persist_semantic_audit(revision,&json!({"completed":true,"findings":[{
            "source_unit_id":edges[0]["source_unit_id"],"code":"SEMANTIC_NEGATION","severity":"high",
            "message":"Потеряно отрицание.","evidence":{"finding_key":"SF_negation","target_slot_id":"S0",
                "source_excerpt":"没有","translation_excerpt":"открыл","confidence":0.99,
                "uncertain":false,"repair_allowed":true,"effective_evidence_basis":"SOURCE_EXPLICIT"}
        }]}),3.0).unwrap();
        Self {
            session: Some(session),
            store: Some(store),
            root,
            revision,
            settings: json!({"stream":true,
            "allow_incomplete":true,"max_output_tokens":8,"system_instruction":"Translation","_fuul_model_output_limit":true}),
            cancel: Cancellation::default(),
            drain: Cancellation::default(),
        }
    }
    fn request(&self) -> Request<'_> {
        Request {
            model_id: "m",
            settings: &self.settings,
            role: "translation",
            cancel: &self.cancel,
            drain: &self.drain,
        }
    }
    fn count(&self) -> usize {
        self.session
            .as_ref()
            .unwrap()
            .ledger
            .timestamps("synthetic-key", "m")
            .unwrap()
            .len()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        self.store.take();
        self.session.take();
        if let Err(error) = fs::remove_dir_all(&self.root) {
            if !std::thread::panicking() {
                panic!("fixture cleanup: {error}");
            }
        }
    }
}

struct Recorded {
    role: &'static str,
    tokens: i64,
    outcome: Option<Value>,
}
impl Sender for Recorded {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        assert_eq!(request.role, self.role);
        assert_eq!(request.settings["stream"], false);
        assert_eq!(request.settings["allow_incomplete"], false);
        assert_eq!(request.settings["max_output_tokens"], self.tokens);
        assert!(request.settings["system_instruction"].is_null());
        lease
            .execute_with(request, |_| {
                let outcome = self.outcome.take().expect("unexpected request");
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

fn generation() -> Recorded {
    Recorded {
        role: "targeted_repair",
        tokens: 4096,
        outcome: Some(json!({"status":"ok","text":
        json!({"repairs":[{"target_slot_id":"S0","replacement":"Он не открыл дверь."}]}).to_string()})),
    }
}
fn verifier(status: &str) -> Recorded {
    Recorded {
        role: "repair_verify",
        tokens: 2048,
        outcome: Some(json!({"status":"ok","text":
        json!({"verdicts":[{"finding_key":"SF_negation","target_slot_id":"S0","status":status,
            "repaired_excerpt":"не открыл","reason":"Проверено."}]}).to_string()})),
    }
}
fn context() -> BatchGlossary<'static> {
    // Empty project glossary is explicitly expected, not unavailable authority.
    static EMPTY: std::sync::LazyLock<Vec<(String, Value)>> = std::sync::LazyLock::new(Vec::new);
    static AUTH: std::sync::LazyLock<Value> =
        std::sync::LazyLock::new(|| json!({"status":"EMPTY_EXPECTED"}));
    static MEM: std::sync::LazyLock<Value> = std::sync::LazyLock::new(|| json!({}));
    BatchGlossary {
        glossary: &EMPTY,
        versions: &EMPTY,
        folder: "fixture",
        authority: &AUTH,
        snapshots: &MEM,
        enabled: false,
        advisory_limit: 24,
    }
}

#[tokio::test]
async fn paid_candidate_survives_reopen_and_pending_verify_without_regeneration() {
    let f = Fixture::new(4);
    let lease = f.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let mut store = QualityStore::open(&f.root).unwrap();
    let draft = store.prepare_repair(f.revision).unwrap().unwrap();
    let generated = generate(&lease, draft, f.request(), true, &mut generation())
        .await
        .unwrap()
        .unwrap();
    assert_eq!(f.count(), 1);
    let saved = generated.persist(&mut store, &context(), 4.0).unwrap();
    assert_eq!(saved["status"], "REPAIR_PENDING_VERIFY");
    let id = saved["candidate_id"].as_i64().unwrap();
    assert!(store.prepare_repair(f.revision).unwrap().is_none());
    assert_eq!(
        generated.persist(&mut store, &context(), 4.0).unwrap()["status"],
        "ALREADY_PENDING"
    );
    drop(store);
    let mut store = QualityStore::open(&f.root).unwrap();
    let recovered = store.prepare_repair_verification(id).unwrap().unwrap();
    let mut partial = Recorded {
        role: "repair_verify",
        tokens: 2048,
        outcome: Some(json!({"status":"error","kind":"PARTIAL_GENERATION",
        "partial_text":"{\"verdicts\":[]}"})),
    };
    let report = verify(&lease, recovered, f.request(), &mut partial)
        .await
        .unwrap();
    assert_eq!(
        report.persist(&mut store, 5.0).unwrap()["status"],
        "REPAIR_PENDING_VERIFY"
    );
    let recovered = store.prepare_repair_verification(id).unwrap().unwrap();
    let report = verify(&lease, recovered, f.request(), &mut verifier("RESOLVED"))
        .await
        .unwrap();
    assert_eq!(
        report.persist(&mut store, 6.0).unwrap()["status"],
        "VERIFIED_AWAITING_PROMOTION"
    );
    assert_eq!(f.count(), 3);
    drop(store);
    let mut store = QualityStore::open(&f.root).unwrap();
    let recovered = store.prepare_repair_verification(id).unwrap().unwrap();
    let mut never = Recorded {
        role: "repair_verify",
        tokens: 2048,
        outcome: None,
    };
    let report = verify(&lease, recovered, f.request(), &mut never)
        .await
        .unwrap();
    assert_eq!(
        report.persist(&mut store, 7.0).unwrap()["status"],
        "VERIFIED_AWAITING_PROMOTION"
    );
    assert_eq!(f.count(), 3);
    assert_eq!(store.revisions("one.xhtml").unwrap().len(), 1);
    assert!(
        store.revision(f.revision).unwrap().unwrap()["translated_content"]
            .as_str()
            .unwrap()
            .contains("Он открыл дверь.")
    );
    assert!(
        store.repair_candidate(id).unwrap().unwrap()["candidate_content"]
            .as_str()
            .unwrap()
            .contains("Он не открыл дверь.")
    );
}

#[tokio::test]
async fn reserve_and_stale_draft_protect_generation() {
    let f = Fixture::new(1);
    let lease = f.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let store = QualityStore::open(&f.root).unwrap();
    let draft = store.prepare_repair(f.revision).unwrap().unwrap();
    let mut never = Recorded {
        role: "targeted_repair",
        tokens: 4096,
        outcome: None,
    };
    assert!(
        generate(&lease, draft.clone(), f.request(), false, &mut never)
            .await
            .unwrap()
            .is_none()
    );
    assert!(matches!(
        generate(&lease, draft, f.request(), true, &mut never).await,
        Err(Error::Budget {
            remaining: 1,
            required: 2
        })
    ));
    assert_eq!(f.count(), 0);
}

#[tokio::test]
async fn verifier_rejection_preserves_original_revision() {
    let f = Fixture::new(2);
    let lease = f.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let mut store = QualityStore::open(&f.root).unwrap();
    let draft = store.prepare_repair(f.revision).unwrap().unwrap();
    let generated = generate(&lease, draft, f.request(), true, &mut generation())
        .await
        .unwrap()
        .unwrap();
    let saved = generated.persist(&mut store, &context(), 4.0).unwrap();
    let id = saved["candidate_id"].as_i64().unwrap();
    let recovered = store.prepare_repair_verification(id).unwrap().unwrap();
    let report = verify(
        &lease,
        recovered,
        f.request(),
        &mut verifier("NEW_LOCAL_REGRESSION"),
    )
    .await
    .unwrap();
    assert_eq!(
        report.persist(&mut store, 5.0).unwrap()["status"],
        "REPAIR_REJECTED"
    );
    assert_eq!(
        store.repair_candidate(id).unwrap().unwrap()["verification_status"],
        "rejected"
    );
    assert_eq!(
        store.revision(f.revision).unwrap().unwrap()["quality_status"],
        "rejected"
    );
    assert!(store.prepare_repair_verification(id).unwrap().is_none());
    assert_eq!(store.revisions("one.xhtml").unwrap().len(), 1);
    assert_eq!(f.count(), 2);
}

#[tokio::test]
async fn session_repair_tasks_deduplicate_and_reject_rescued_worker_result() {
    use fuul_storage_core::queue::Queue;
    let f = Fixture::new(4);
    let lease = f.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let mut store = QualityStore::open(&f.root).unwrap();
    let draft = store.prepare_repair(f.revision).unwrap().unwrap();
    let generated = generate(&lease, draft, f.request(), true, &mut generation())
        .await
        .unwrap()
        .unwrap();
    let saved = generated.persist(&mut store, &context(), 4.0).unwrap();
    let id = saved["candidate_id"].as_i64().unwrap();
    let queue = Queue::new().unwrap();
    queue
        .add(
            "regular",
            &json!(["epub", "book.epub", "one.xhtml"]),
            0,
            0.0,
        )
        .unwrap();
    assert_eq!(
        queue.schedule_pending_repairs(&store, "session-a").unwrap(),
        1
    );
    assert_eq!(
        queue.schedule_pending_repairs(&store, "session-a").unwrap(),
        0
    );
    let claim = queue.claim("old-worker").unwrap().unwrap();
    assert_eq!(claim.payload, json!(["repair_verify_task", id]));
    let expected = queue
        .finalization_view(&claim.task_id, "old-worker")
        .unwrap()
        .unwrap();
    let verification = store.prepare_repair_verification(id).unwrap().unwrap();
    let report = verify(&lease, verification, f.request(), &mut verifier("RESOLVED"))
        .await
        .unwrap();
    queue.rescue("old-worker", 5.0).unwrap();
    assert_eq!(
        queue.schedule_pending_repairs(&store, "session-b").unwrap(),
        0
    );
    let current = queue.claim("new-worker").unwrap().unwrap();
    assert_eq!(current.task_id, claim.task_id);
    assert_eq!(
        report
            .persist_owned(&queue, &expected, &f.root, 5.0)
            .unwrap()["status"],
        "STALE_OWNER"
    );
    assert!(store
        .prepare_repair_verification(id)
        .unwrap()
        .unwrap()
        .verified()
        .is_none());
    let expected = queue
        .finalization_view(&claim.task_id, "new-worker")
        .unwrap()
        .unwrap();
    let verification = store.prepare_repair_verification(id).unwrap().unwrap();
    let mut partial = Recorded {
        role: "repair_verify",
        tokens: 2048,
        outcome: Some(json!({"status":"error","kind":"PARTIAL_GENERATION",
        "partial_text":"{\"verdicts\":[]}"})),
    };
    let report = verify(&lease, verification, f.request(), &mut partial)
        .await
        .unwrap();
    assert_eq!(
        report
            .persist_owned(&queue, &expected, &f.root, 6.0)
            .unwrap()["status"],
        "QUALITY_PENDING_VERIFY"
    );
    assert!(queue
        .finalization_view(&claim.task_id, "new-worker")
        .unwrap()
        .is_none());
    assert_eq!(
        queue.schedule_pending_repairs(&store, "session-a").unwrap(),
        0
    );
    assert_eq!(
        queue.schedule_pending_repairs(&store, "session-c").unwrap(),
        1
    );
    assert_eq!(
        queue.claim("next").unwrap().unwrap().payload,
        json!(["repair_verify_task", id])
    );
    assert_eq!(f.count(), 3);
}
