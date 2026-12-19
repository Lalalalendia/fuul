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
        .query_row(
            "SELECT advertised_book_ids FROM erolate_ad_log",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(saved, "[9]");
}

const CRASH_FIXTURE: &str = "FUUL_EROLATE_TEST_KILL_AFTER_COMMIT";

// The parent launches only this test in an independent process. It waits for
// the post-commit marker and kills the process while the SQLite handle is live.
#[test]
fn crash_child_holds_committed_wal() {
    let Some(path) = std::env::var_os(CRASH_FIXTURE) else {
        return;
    };
    let root = Scratch(PathBuf::from(path));
    let mut db = root.open();
    let tx = db
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .unwrap();
    begin(&tx, &proof()).unwrap();
    tx.commit().unwrap();
    fs::write(root.0.join("intent-committed"), b"ready").unwrap();
    loop {
        std::thread::park_timeout(std::time::Duration::from_secs(60));
    }
}

#[test]
fn killed_process_keeps_receipt_and_blocks_blind_retry() {
    use std::{
        process::{Command, Stdio},
        time::{Duration, Instant},
    };

    let root = Scratch::new();
    let mut child = Command::new(std::env::current_exe().unwrap())
        .args([
            "--exact",
            "project_store::erolate::erolate_ad_receipt::tests::crash_child_holds_committed_wal",
            "--nocapture",
        ])
        .env(CRASH_FIXTURE, &root.0)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let start = Instant::now();
    let marker = root.0.join("intent-committed");
    while !marker.is_file() && start.elapsed() < Duration::from_secs(20) {
        if child.try_wait().unwrap().is_some() {
            break;
        }
        std::thread::sleep(Duration::from_millis(25));
    }
    let ready = marker.is_file();
    // Always reap the child before assertions, even when setup timed out.
    let killed = child.kill();
    let exit = child.wait().unwrap();
    assert!(ready && killed.is_ok() && !exit.success());
    let mut db = root.open();
    let proof = proof();
    assert_eq!(status(&db), "review");
    assert_eq!(load(&db, 5, 42).unwrap(), proof);
    {
        let tx = db.transaction().unwrap();
        assert!(begin(&tx, &proof).is_err());
        assert!(finish(&tx, &proof, &["c".repeat(64)]).is_err());
    }
    assert_eq!(status(&db), "review");
    let tx = db.transaction().unwrap();
    finish(&tx, &proof, &proof.after).unwrap();
    tx.commit().unwrap();
    assert_eq!(status(&db), "done");
}
