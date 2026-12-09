use super::wall_time;
use crate::{Request, Session};
use fuul_provider_core::{
    network::Config,
    transport::{Attempt, Cancellation},
};
use fuul_storage_core::key_settings::auth_state;
use serde_json::{json, Value};
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "fuul-session-settings-{}-{}-{}",
            std::process::id(),
            wall_time().unwrap(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        Self(path)
    }

    fn open(&self, provider: Value, keys: &[String]) -> Session {
        Session::open_from_settings(
            provider,
            &json!({}),
            keys,
            &self.0.join("settings.json"),
            &self.0.join("rpd_ledger.sqlite3"),
            "m",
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

#[tokio::test]
async fn rejected_key_is_excluded_after_reopening_and_http_200_verifies() {
    let fixture = Fixture::new();
    let first = format!("AIza{}", "a".repeat(35));
    let second = format!("AQ.{}", "b".repeat(40));
    let keys = vec![first.clone(), second.clone()];
    let path = fixture.0.join("settings.json");
    let data = json!({"api_keys_with_status":keys.iter().map(|key|json!({
        "key":key,"provider":"gemini","status_by_model":{}
    })).collect::<Vec<_>>()});
    fs::write(&path, serde_json::to_vec(&data).unwrap()).unwrap();
    let provider = json!({"models":{"test":{"id":"m","rpd":10,"max_output_tokens":100}}});
    {
        let session = fixture.open(provider.clone(), &keys);
        let lease = session.lease_key().unwrap().unwrap();
        assert_eq!(lease.key, first);
        let failure = json!({"error":{"kind":"AUTHENTICATION","http_status":401},
            "payload":["epub","book","chapter"],"history":{}});
        let decision = lease.handle_worker_failure("m", &failure).unwrap();
        assert_eq!(decision["key_status_saved"], true);
    }
    {
        let session = fixture.open(provider, &keys);
        let lease = session.lease_key().unwrap().unwrap();
        assert_eq!(lease.key, second);
        let settings = json!({"prompt":"test"});
        let cancel = Cancellation::default();
        let drain = Cancellation::default();
        let request = Request {
            model_id: "m",
            settings: &settings,
            role: "translation",
            cancel: &cancel,
            drain: &drain,
        };
        let result = lease
            .execute_with(request, |_| async {
                Ok(Attempt {
                    http_status: Some(200),
                    auth_verified: true,
                    outcome: json!({"status":"error","kind":"VALIDATION"}),
                })
            })
            .await
            .unwrap();
        assert_eq!(result.key_status_saved, Some(true));
    }
    let saved: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    assert_eq!(auth_state(&saved["api_keys_with_status"][0]), "rejected");
    assert_eq!(auth_state(&saved["api_keys_with_status"][1]), "verified");
}
