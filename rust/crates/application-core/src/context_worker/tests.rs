use super::{run, ContextRequest, Sender};
use crate::{types::Result, Execution, KeyLease, Request, Session};
use fuul_provider_core::{
    network::Config,
    transport::{Attempt, Cancellation},
};
use fuul_source_core::epub_export;
use fuul_storage_core::queue::{
    context_tasks::{load_chapter_context, ContextBatch, ContextRules},
    Queue, Requeue,
};
use serde_json::{json, Value};
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::Duration,
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-context-{}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        epub_export::create(&root.join("book.epub"), &epub_export::Book {
            title: "书".into(),
            author: "Author".into(),
            language: "zh".into(),
            uuid: "urn:uuid:00000000-0000-0000-0000-000000000089".into(),
            chapters: vec![
                epub_export::Chapter {
                    filename:"one.xhtml".into(), title:"One".into(),
                    content:"<html><body><p>林月走进城。</p></body></html>".into(),
                },
                epub_export::Chapter {
                    filename:"two.xhtml".into(), title:"Two".into(),
                    content:"<html><body><p>北冥宗。</p></body></html>".into(),
                },
            ],
            resources:Vec::new(),
            cover:None,
        }).unwrap();
        Self(root)
    }

    fn epub(&self) -> PathBuf {
        self.0.join("book.epub")
    }

    fn queue(&self) -> Queue {
        let queue = Queue::new().unwrap();
        queue.add("batch", &json!(["chapter_context_task",self.epub(),
            ["OEBPS/one.xhtml","OEBPS/two.xhtml"],{}]), 0, 0.0).unwrap();
        queue
    }

    fn session(&self) -> Session {
        Session::open(
            json!({"models":{"test":{"id":"m","rpd":20,"rpm":0,"max_output_tokens":8192}}}),
            &json!({}),
            vec!["synthetic-key".into()],
            &self.0.join("rpd.sqlite"),
            Config::new(2, 0.0),
        ).unwrap()
    }

    fn config(&self) -> crate::session_runtime::RuntimeConfig {
        crate::session_runtime::RuntimeConfig {
            session_id:"context-test".into(),
            project:self.0.clone(),
            epub:self.epub(),
            snapshot:self.0.join("queue.sqlite"),
            max_workers:1,
            ramp_up:Duration::ZERO,
            monitor:Duration::from_millis(1),
            snapshot_interval:Duration::from_millis(2),
            continue_repairs:false,
        }
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        if let Err(error) = fs::remove_dir_all(&self.0) {
            if !std::thread::panicking() {
                panic!("fixture cleanup: {error}");
            }
        }
    }
}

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
        lease.execute_with(request, move |_| async move {
            Ok(Attempt {
                http_status:Some(200),
                auth_verified:true,
                outcome:json!({"status":"ok","text":raw}),
            })
        }).await
    }
}

#[tokio::test]
async fn incomplete_response_persists_first_chapter_and_only_retries_missing() {
    let f = Fixture::new();
    let queue = f.queue();
    let epub = f.epub();
    let glossary = vec![("林月".into(), json!({"rus":"Линь Юэ","note":"персонаж; мужчина"}))];
    let authority = json!({"status":"READY"});
    let versions = vec![];
    let rules = ContextRules {
        project:&f.0, epub:&epub, glossary:&glossary, versions:&versions,
        authority:&authority, advisory_limit:24,
    };
    let session = f.session();
    let lease = session.lease_key().unwrap().unwrap();
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let settings = json!({"stream":false});
    let input = || ContextRequest {
        task:"batch", worker:"worker",
        request:Request {
            model_id:"m", settings:&settings, role:"translation", cancel:&cancel, drain:&drain,
        },
        rules, allow_provider:true, now:1.0,
    };
    queue.claim("worker").unwrap().unwrap();
    let mut first = Recorded {
        expected:"OEBPS/one.xhtml", excluded:None,
        raw:Some(r#"{"c0":{"summary":"first","active_entities":[{"source_name":"林月","gender_or_grammar":"женщина"}]}}"#),
    };
    let result = run(&lease, &queue, input(), &mut first).await.unwrap();
    assert_eq!(result["status"], "CONTEXT_INCOMPLETE");
    assert_eq!(result["missing"], json!(["c1"]));
    assert_eq!(result["conflicts"], 1);
    assert_eq!(load_chapter_context(&f.0,"OEBPS/one.xhtml").unwrap().unwrap()["summary"], "first");
    queue.requeue("batch", "worker", Requeue::Retry, None, Some("VALIDATION"), 2.0).unwrap();
    queue.claim("worker").unwrap().unwrap();
    let mut second = Recorded {
        expected:"OEBPS/two.xhtml", excluded:Some("OEBPS/one.xhtml"),
        raw:Some(r#"{"c1":{"summary":"second"}}"#),
    };
    let result = run(&lease, &queue, input(), &mut second).await.unwrap();
    assert_eq!(result["status"], "CONTEXT_SETTLED");
    assert_eq!(result["cached"], 1);
    assert_eq!(session.ledger.timestamps("synthetic-key", "m").unwrap().len(), 2);
    let registry: Value = serde_json::from_slice(
        &fs::read(f.0.join("chapter_context_conflicts.json")).unwrap()
    ).unwrap();
    assert_eq!(registry["chapters"]["OEBPS/one.xhtml"]["conflict_count"], 1);
    assert_eq!(registry["chapters"]["OEBPS/two.xhtml"]["conflict_count"], 0);
}

#[tokio::test]
async fn saved_paid_reply_resumes_locally_through_manager() {
    let f = Fixture::new();
    let epub = f.epub();
    let authority = json!({"status":"EMPTY_EXPECTED"});
    let empty = vec![];
    let rules = ContextRules {
        project:&f.0, epub:&epub, glossary:&empty, versions:&empty,
        authority:&authority, advisory_limit:24,
    };
    let queue = f.queue();
    queue.bind_context_session(epub.to_str().unwrap(), &rules.scope().unwrap()).unwrap();
    queue.claim("old").unwrap().unwrap();
    let owned = queue.finalization_view("batch", "old").unwrap().unwrap();
    let batch = ContextBatch::capture(&owned, rules).unwrap();
    assert!(queue.stage_context_reply(
        &owned, &batch, &batch.pending().unwrap(),
        r#"{"c0":{"summary":"first"},"c1":{"summary":"second"}}"#, false,
    ).unwrap().is_some());
    queue.save_for_epub(&f.config().snapshot, &epub).unwrap();
    let session = f.session();
    let ledger = session.ledger.clone();
    let result = crate::session_runtime::SessionRuntime::resume(session, f.config()).unwrap()
        .run_context(crate::session_runtime::ContextSettings {
            model_id:"m".into(), request:json!({"stream":false}),
            glossary:vec![], versions:vec![], authority, advisory_limit:24,
            allow_provider:false, retry_delay:Duration::from_millis(1), max_transient_retries:3,
        }).await.unwrap();
    assert_eq!(result["status"], "EXECUTION_FINISHED");
    assert_eq!(result["work"]["tasks"]["completed"], 1);
    assert!(ledger.timestamps("synthetic-key", "m").unwrap().is_empty());
    assert_eq!(load_chapter_context(&f.0,"OEBPS/two.xhtml").unwrap().unwrap()["summary"], "second");
}

#[test]
fn context_session_rejects_duplicate_chapters_and_changed_scope() {
    let f = Fixture::new();
    let queue = f.queue();
    let epub = f.epub();
    queue.bind_context_session(epub.to_str().unwrap(), "first").unwrap();
    assert!(queue.bind_context_session(epub.to_str().unwrap(), "second").is_err());
    queue.add("duplicate", &json!(["chapter_context_task",epub,["OEBPS/one.xhtml"],{}]), 0, 1.0).unwrap();
    assert!(queue.bind_context_session(f.epub().to_str().unwrap(), "first").is_err());
}
