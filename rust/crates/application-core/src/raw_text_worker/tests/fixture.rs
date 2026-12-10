use super::super::RawPromptSettings;
use crate::{
    session_runtime::{RawTextSettings, RuntimeConfig},
    Session,
};
use fuul_provider_core::network::Config;
use fuul_storage_core::queue::Queue;
use serde_json::json;
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::Duration,
};

static NEXT: AtomicU64 = AtomicU64::new(0);

pub(super) struct Fixture(pub(super) PathBuf);

impl Fixture {
    pub(super) fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-raw-{}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        fs::write(root.join("source.txt"), "林月").unwrap();
        Self(root)
    }

    pub(super) fn config(&self) -> RuntimeConfig {
        RuntimeConfig {
            session_id: "raw-fixture".into(),
            project: self.0.clone(),
            epub: self.0.join("source.txt"),
            snapshot: self.0.join("queue.sqlite"),
            max_workers: 1,
            ramp_up: Duration::ZERO,
            monitor: Duration::from_millis(1),
            snapshot_interval: Duration::from_millis(2),
            continue_repairs: false,
        }
    }

    pub(super) fn settings(&self) -> RawTextSettings {
        RawTextSettings {
            model_id: "m".into(),
            request: json!({"stream":false,"system_instruction":"unused"}),
            prompt: RawPromptSettings {
                default_prompt: "Default {text}".into(),
                glossary: Vec::new(),
                authority: json!({"status":"EMPTY_EXPECTED"}),
                advisory_limit: 24,
                use_system_instruction: true,
            },
            allow_provider: false,
            retry_delay: Duration::from_millis(1),
            max_transient_retries: 3,
        }
    }

    pub(super) fn queue(&self) -> Queue {
        let queue = Queue::new().unwrap();
        queue
            .add(
                "raw",
                &json!(["raw_text_translation", "林月", "Переведи: {text}"]),
                0,
                0.0,
            )
            .unwrap();
        queue
    }

    pub(super) fn session(&self) -> Session {
        Session::open(
            json!({"models":{"test":{"id":"m","rpd":4,"rpm":0,"max_output_tokens":8192}}}),
            &json!({}),
            vec!["synthetic-key".into()],
            &self.0.join("ledger.sqlite"),
            Config::new(2, 0.0),
        )
        .unwrap()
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
