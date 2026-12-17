use super::{begin, finish, load, Proof};
use rusqlite::{Connection, TransactionBehavior};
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
        let root = std::env::temp_dir().join(format!(
            "fuul-erolate-receipt-{}-{nonce}",
            std::process::id()
        ));
        fs::create_dir(&root).unwrap();
        Self(root)
    }

    fn open(&self) -> Connection {
        let db = Connection::open(self.0.join("erolate.sqlite3")).unwrap();
        db.pragma_update(None, "journal_mode", "WAL").unwrap();
        db.pragma_update(None, "synchronous", "FULL").unwrap();
        db.execute_batch(
            "CREATE TABLE IF NOT EXISTS erolate_ad_log(
                link_id INTEGER,project_id INTEGER,rulate_chapter_id INTEGER,erolate_book_id INTEGER,
                html_hash TEXT,status TEXT,action TEXT,last_error TEXT,advertised_book_ids TEXT,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(link_id,project_id,rulate_chapter_id));",
        )
        .unwrap();
        db
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn proof() -> Proof {
    let digest = "a".repeat(64);
    Proof {
        owner: 1,
        site_user: 12,
        book: 34,
        link: 7,
        project: 5,
        chapter: 42,
        task: json!({"erolate_book_id":9,"html_hash":digest,"advertised_book_ids":[9]}),
        action: "create".into(),
        after: vec!["b".repeat(64), digest],
    }
}

fn status(db: &Connection) -> String {
    db.query_row("SELECT status FROM erolate_ad_log", [], |row| row.get(0))
        .unwrap()
}

#[test]
fn durable_intent_survives_reopen_and_only_exact_proof_settles() {
    let root = Scratch::new();
    let proof = proof();
    {
        let mut db = root.open();
        let tx = db
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .unwrap();
        begin(&tx, &proof).unwrap();
        tx.commit().unwrap();
        assert_eq!(status(&db), "review");
    }
    let mut db = root.open();
    assert_eq!(load(&db, 5, 42).unwrap(), proof);
    {
        let tx = db.transaction().unwrap();
        let mut foreign = proof.clone();
        foreign.link = 8;
        assert!(begin(&tx, &foreign).is_err());
        let mut changed = proof.after.clone();
        changed[0] = "c".repeat(64);
        assert!(finish(&tx, &proof, &changed).is_err());
    }
    assert_eq!(status(&db), "review");
    let tx = db.transaction().unwrap();
    finish(&tx, &proof, &proof.after).unwrap();
    tx.commit().unwrap();
    assert_eq!(status(&db), "done");
    assert!(load(&db, 5, 42).is_err());
    let saved: String = db
        .query_row("SELECT advertised_book_ids FROM erolate_ad_log", [], |row| {
            row.get(0)
        })
        .unwrap();
    assert_eq!(saved, "[9]");
}
