use super::{auth_state, KeySettings};
use crate::{rpd_ledger::RpdLedger, settings_io};
use serde_json::{json, Value};
use std::path::PathBuf;
use std::{
    fs,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
    thread,
    time::{SystemTime, UNIX_EPOCH},
};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "fuul-settings-{}-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        Self(root)
    }

    fn write(&self, data: &Value) -> KeySettings {
        let path = self.0.join("settings.json");
        fs::write(&path, serde_json::to_vec(data).unwrap()).unwrap();
        KeySettings::new(&path)
    }

    fn read(&self) -> Value {
        settings_io::read(&self.0.join("settings.json")).unwrap()
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        if let Err(error) = fs::remove_dir_all(&self.0) {
            if !thread::panicking() {
                panic!("fixture cleanup: {error}");
            }
        }
    }
}

#[test]
fn import_restart_reset_and_preserve_unrelated_data() {
    let fixture = Fixture::new();
    let store = fixture.write(&json!({
        "custom_prompt":"Сохранить",
        "api_keys_with_status":[{"key":"synthetic","provider":"gemini","extra":7,
            "status_by_model":{"m":{"requests":[100.0,{"id":"legacy-id","ts":101.0}],
            "exhausted_at":null,"exhausted_level":0,"other":true}}}]
    }));
    let ledger = RpdLedger::open(&fixture.0.join("rpd_ledger.sqlite3")).unwrap();
    let rows = store.prepare(&ledger).unwrap();
    assert_eq!(rows[0]["status_by_model"]["m"]["requests"], json!([]));
    store.prepare(&ledger).unwrap();
    assert_eq!(
        ledger.timestamps("synthetic", "m").unwrap(),
        vec![100.0, 101.0]
    );
    assert!(store
        .mark_auth(
            "synthetic",
            "verified",
            "provider_accepted",
            Some(200),
            102.0
        )
        .unwrap());
    assert!(!store
        .mark_auth(
            "synthetic",
            "verified",
            "provider_accepted",
            Some(200),
            103.0
        )
        .unwrap());
    assert_eq!(
        fixture.read()["api_keys_with_status"][0]["auth_status"]["updated_at"],
        102.0
    );
    store.mark_exhausted("synthetic", "m", 104.0).unwrap();
    store
        .mark_auth(
            "synthetic",
            "rejected",
            "provider_rejected",
            Some(401),
            105.0,
        )
        .unwrap();
    let reopened = KeySettings::new(&fixture.0.join("settings.json"));
    assert_eq!(
        auth_state(&reopened.prepare(&ledger).unwrap()[0]),
        "rejected"
    );
    assert!(reopened.clear("synthetic", "m", 106.0).unwrap());
    let saved = fixture.read();
    let key = &saved["api_keys_with_status"][0];
    assert_eq!(auth_state(key), "unverified");
    assert!(key["status_by_model"]["m"]["exhausted_at"].is_null());
    assert_eq!(key["status_by_model"]["m"]["other"], true);
    assert_eq!(key["extra"], 7);
    assert_eq!(saved["custom_prompt"], "Сохранить");
    assert_eq!(ledger.timestamps("synthetic", "m").unwrap().len(), 2);
}

#[test]
fn concurrent_edits_do_not_overwrite_other_keys() {
    let fixture = Fixture::new();
    let store = Arc::new(fixture.write(&json!({
        "api_keys_with_status":(0..12).map(|i|json!({
            "key":format!("synthetic-{i}"),"provider":"gemini","status_by_model":{}
        })).collect::<Vec<_>>()
    })));
    let threads: Vec<_> = (0..12)
        .map(|i| {
            let store = Arc::clone(&store);
            thread::spawn(move || {
                let key = format!("synthetic-{i}");
                store.mark_exhausted(&key, "m", 100.0).unwrap();
                store
                    .mark_auth(&key, "rejected", "provider_rejected", Some(401), 101.0)
                    .unwrap();
            })
        })
        .collect();
    for worker in threads {
        worker.join().unwrap();
    }
    for row in fixture.read()["api_keys_with_status"].as_array().unwrap() {
        assert_eq!(auth_state(row), "rejected");
        assert_eq!(row["status_by_model"]["m"]["exhausted_level"], 2);
    }
}

#[test]
fn malformed_and_ambiguous_legacy_never_overwrite_settings() {
    let fixture = Fixture::new();
    let path = fixture.0.join("settings.json");
    let data = json!({"api_keys_with_status":[{"key":"synthetic","requests":[1.0]}]});
    let store = fixture.write(&data);
    let ledger = RpdLedger::open(&fixture.0.join("rpd_ledger.sqlite3")).unwrap();
    assert!(store.prepare(&ledger).is_err());
    assert_eq!(fixture.read(), data);
    fs::write(&path, b"broken json").unwrap();
    assert!(store.mark_exhausted("synthetic", "m", 100.0).is_err());
    assert_eq!(fs::read(&path).unwrap(), b"broken json");
}
