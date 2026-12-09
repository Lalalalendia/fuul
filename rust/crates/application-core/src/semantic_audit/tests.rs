use super::{run, AuditRequest, Sender};
use crate::{
    types::{Error, Result},
    Execution, KeyLease, Request, Session,
};
use fuul_provider_core::{
    network::Config,
    transport::{Attempt, Cancellation},
};
use fuul_storage_core::quality_store::{AuditSnapshot, QualityStore, Revision};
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
    snapshot: AuditSnapshot,
    settings: Value,
    cancel: Cancellation,
    drain: Cancellation,
}

impl Fixture {
    fn new(rpd: i64) -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-semantic-{}-{}-{}",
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
        let source = "<body><p>他没有开门。</p></body>";
        let registered = store.register_source("one.xhtml", source, 1.0).unwrap();
        let unit = registered
            .units
            .iter()
            .find(|u| !u["translation_order"].is_null())
            .unwrap();
        let edges = [
            json!({"source_unit_id":unit["source_unit_id"],"source_text":unit["source_text"],
            "target_slot_id":"T0","target_fragment_id":"F0","translated_text":"Он открыл дверь.","alignment_kind":"EXACT"}),
        ];
        let revision = store
            .record_revision(Revision {
                original_path: "one.xhtml",
                source,
                translated: "<body><p>Он открыл дверь.</p></body>",
                suffix: "_ru.xhtml",
                provider: Some("Gemini"),
                document: Some(&registered.document_id),
                provenance: &edges,
                quality_status: "review_required",
                now: 2.0,
            })
            .unwrap();
        let snapshot = store.audit_snapshot(revision).unwrap().unwrap();
        Self {
            session: Some(session),
            store: Some(store),
            root,
            revision,
            snapshot,
            settings: json!({"stream":true,"allow_incomplete":true,"system_instruction":"Translation only",
                "max_output_tokens":8,"_fuul_model_output_limit":true}),
            cancel: Cancellation::default(),
            drain: Cancellation::default(),
        }
    }

    fn input(&self, enabled: bool) -> AuditRequest<'_> {
        AuditRequest {
            request: Request {
                model_id: "m",
                settings: &self.settings,
                role: "translation",
                cancel: &self.cancel,
                drain: &self.drain,
            },
            authority: &Value::Null,
            enabled,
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

struct Recorded(Option<Value>);

impl Sender for Recorded {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        assert_eq!(request.role, "semantic_audit");
        assert_eq!(request.settings["stream"], false);
        assert_eq!(request.settings["allow_incomplete"], false);
        assert_eq!(request.settings["max_output_tokens"], 4096);
        assert!(request.settings["system_instruction"].is_null());
        assert_eq!(request.settings["_fuul_model_output_limit"], false);
        let prompt = request.settings["prompt"].as_str().unwrap();
        assert!(prompt.contains("SOURCE_UNITS:"));
        assert!(prompt.contains("TARGET_SLOTS:"));
        assert!(prompt.contains("Он открыл дверь."));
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

fn negative(snapshot: &AuditSnapshot) -> Value {
    let unit = snapshot
        .units()
        .iter()
        .find(|u| !u["translation_order"].is_null())
        .unwrap();
    json!({"status":"ok","text":json!({"findings":[{
        "source_unit_id":unit["source_unit_id"],"target_slot_id":"T0","category":"NEGATION",
        "severity":"high","confidence":0.99,"source_excerpt":"没有","translation_excerpt":"открыл",
        "message":"Потеряно отрицание."
    }]}).to_string()})
}

#[tokio::test]
async fn audit_charges_once_and_persists_exact_revision() {
    let f = Fixture::new(3);
    let lease = f.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let mut recorded = Recorded(Some(negative(&f.snapshot)));
    let report = run(&lease, f.snapshot.clone(), f.input(true), &mut recorded)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(f.count(), 1);
    assert_eq!(report.result()["completed"], true);
    assert_eq!(report.result()["findings"][0]["repair_allowed"], true);
    assert_eq!(report.result()["auditor"]["model_id"], "m");
    let mut store = QualityStore::open(&f.root).unwrap();
    let saved = report.persist(&mut store, 3.0).unwrap();
    assert_eq!(saved["status"], "AUDIT_PERSISTED");
    assert_eq!(
        store.revision(f.revision).unwrap().unwrap()["quality_status"],
        "rejected"
    );
    assert_eq!(store.findings(f.revision, true).unwrap().len(), 1);
    assert_eq!(
        report.persist(&mut store, 4.0).unwrap()["status"],
        "STALE_REVISION"
    );
    assert_eq!(f.count(), 1);
}

#[tokio::test]
async fn disabled_and_reserved_audit_do_not_start_provider() {
    let f = Fixture::new(2);
    let lease = f.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let mut recorded = Recorded(None);
    assert!(
        run(&lease, f.snapshot.clone(), f.input(false), &mut recorded)
            .await
            .unwrap()
            .is_none()
    );
    assert!(matches!(
        run(&lease, f.snapshot.clone(), f.input(true), &mut recorded).await,
        Err(Error::Budget {
            remaining: 2,
            required: 3
        })
    ));
    assert_eq!(f.count(), 0);
}

#[tokio::test]
async fn partial_audit_never_passes_and_changed_state_cannot_be_overwritten() {
    let f = Fixture::new(10);
    let lease = f.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let mut recorded = Recorded(Some(json!({"status":"error","kind":"PARTIAL_GENERATION",
        "partial_text":"{\"findings\":[]}"})));
    let report = run(&lease, f.snapshot.clone(), f.input(true), &mut recorded)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(report.result()["completed"], false);
    assert_eq!(
        report.result()["findings"][0]["code"],
        "SEMANTIC_AUDIT_UNAVAILABLE"
    );
    let mut store = QualityStore::open(&f.root).unwrap();
    store.set_quality_status(f.revision, "accepted").unwrap();
    assert_eq!(
        report.persist(&mut store, 3.0).unwrap()["status"],
        "STALE_REVISION"
    );
    assert!(store.findings(f.revision, true).unwrap().is_empty());
    assert_eq!(f.count(), 1);
    let current = store.audit_snapshot(f.revision).unwrap().unwrap();
    recorded.0 = Some(json!({"status":"ok","text":"{"}));
    let report = run(&lease, current, f.input(true), &mut recorded)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(report.result()["completed"], false);
    assert_eq!(
        report.persist(&mut store, 4.0).unwrap()["status"],
        "AUDIT_PERSISTED"
    );
    assert_eq!(
        store.revision(f.revision).unwrap().unwrap()["quality_status"],
        "audit_unavailable"
    );
    assert_eq!(f.count(), 2);
}
