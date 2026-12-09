use super::super::PrimaryChapter;
use crate::{chapter_finalize::LocalChapter, chapter_publish::PublishChapter, Request, Session};
use fuul_provider_core::{network::Config, transport::Cancellation};
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
    time::{SystemTime, UNIX_EPOCH},
};

static NEXT: AtomicU64 = AtomicU64::new(0);

pub(super) struct Fixture {
    pub(super) session: Option<Session>,
    pub(super) root: PathBuf,
    pub(super) queue: Queue,
    pub(super) project: PathBuf,
    rows: Vec<Value>,
    settings: Value,
    cancel: Cancellation,
    drain: Cancellation,
}

impl Fixture {
    pub(super) fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-primary-{}-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        let project = root.join("project");
        fs::create_dir(&project).unwrap();
        let (epub, chapter, rows) = super::book::build(&root);
        let queue = Queue::new().unwrap();
        queue
            .add(
                "parent",
                &json!(["epub", epub.to_str().unwrap(), chapter]),
                0,
                0.0,
            )
            .unwrap();
        queue.claim("worker").unwrap().unwrap();
        let provider = json!({"models":{"test":{"id":"m","rpd":10,"rpm":0,"max_output_tokens":8192,"min_thinking_budget":false}}});
        let session = Session::open(
            provider,
            &json!({}),
            vec!["synthetic-key".into()],
            &root.join("rpd.sqlite3"),
            Config::new(2, 0.0),
        )
        .unwrap();
        Self {
            session: Some(session),
            root,
            queue,
            project,
            rows,
            settings: json!({"stream":false}),
            cancel: Cancellation::default(),
            drain: Cancellation::default(),
        }
    }

    pub(super) fn batch_epub(&self) -> PathBuf {
        super::book::build_batch(&self.root)
    }

    pub(super) fn input(&self) -> PrimaryChapter<'_> {
        PrimaryChapter {
            publication: PublishChapter {
                local: LocalChapter {
                    parent: "parent",
                    worker: "worker",
                    source_hash: "",
                    chapter_no: 1,
                    document: "",
                    glossary: &[],
                    review_directory: &self.root,
                },
                project: &self.project,
                output_directory: Path::new("translated"),
                suffix: "_ru.xhtml",
                provider: Some("Gemini"),
                overwrite: false,
                now: 100.0,
            },
            request: Request {
                model_id: "m",
                settings: &self.settings,
                role: "translation",
                cancel: &self.cancel,
                drain: &self.drain,
            },
            job: "j0",
            custom_prompt: "Литературный стиль",
            glossary_context: "",
        }
    }

    pub(super) fn response(&self, partial: bool) -> String {
        let count = self.rows.len() - usize::from(partial);
        self.rows[..count]
            .iter()
            .enumerate()
            .map(|(i, row)| {
                json!({"job_id":"j0","covers":row[1],"translation":match i {
                    0=>"Глава первая",1=>"Герой вошёл в комнату.",_=>"За окном наступил вечер."
                }})
                .to_string()
            })
            .collect::<Vec<_>>()
            .join("\n")
    }

    pub(super) fn count(&self) -> usize {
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
        self.session.take();
        if let Err(error) = fs::remove_dir_all(&self.root) {
            if !std::thread::panicking() {
                panic!("fixture cleanup: {error}");
            }
        }
    }
}
