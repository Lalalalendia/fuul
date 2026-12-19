use super::manage;
use crate::{
    rpd_ledger::{key_hash, RpdLedger},
    settings_io,
};
use serde_json::json;
use std::{
    fs,
    path::PathBuf,
    time::{SystemTime, UNIX_EPOCH},
};

struct Scratch(PathBuf);

impl Scratch {
    fn new() -> Self {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = std::env::temp_dir().join(format!("fuul-keys-{}-{nonce}", std::process::id()));
        fs::create_dir(&path).unwrap();
        let path = path.canonicalize().unwrap();
        fs::write(
            path.join(".fuul-workspace-ready"),
            b"FUUL local workspace v1\n",
        )
        .unwrap();
        fs::create_dir(path.join("gemini")).unwrap();
        Self(path)
    }

    fn settings(&self) -> PathBuf {
        self.0.join("gemini/settings.json")
    }

    fn ledger(&self) -> PathBuf {
        self.0.join("gemini/rpd_ledger.sqlite3")
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn key(character: char) -> String {
    format!("AIza{}", character.to_string().repeat(35))
}

#[test]
fn existing_keys_never_get_a_replacement_empty_ledger() {
    let root = Scratch::new();
    let original = json!({
        "api_keys_with_status":[{"key":key('a'),"provider":"gemini","status_by_model":{}}],
        "unrelated":"preserve"
    });
    fs::write(root.settings(), serde_json::to_vec(&original).unwrap()).unwrap();
    let list = manage(&root.0, &json!({"action":"list"})).unwrap();
    assert_eq!(list["ledger_present"], false);
    assert!(!list.to_string().contains(&key('a')));
    assert!(manage(
        &root.0,
        &json!({"action":"add","key":key('b'),"initialize_empty_ledger":true})
    )
    .is_err());
    assert!(!root.ledger().exists());
    assert_eq!(settings_io::read(&root.settings()).unwrap(), original);
}

#[test]
fn pending_history_and_retained_manifest_protect_key_removal() {
    let root = Scratch::new();
    let secret = key('a');
    let original = json!({"api_keys_with_status":[{
        "key":secret,"provider":"gemini",
        "status_by_model":{"gemini-2.5-flash":{"requests":[100.0]}}
    }]});
    fs::write(root.settings(), serde_json::to_vec(&original).unwrap()).unwrap();
    drop(RpdLedger::open(&root.ledger()).unwrap());
    let remove = json!({"action":"remove","id":key_hash(&secret)});
    assert!(manage(&root.0, &remove).is_err());
    manage(&root.0, &json!({"action":"migrate"})).unwrap();
    let manifest = root.0.join(".fuul-translation-live-batch.json");
    fs::write(&manifest, b"{}").unwrap();
    assert!(manage(&root.0, &remove).is_err());
    fs::remove_file(manifest).unwrap();
    manage(&root.0, &remove).unwrap();
    let ledger = RpdLedger::open(&root.ledger()).unwrap();
    assert_eq!(
        ledger.timestamps(&secret, "gemini-2.5-flash").unwrap(),
        vec![100.0]
    );
}
