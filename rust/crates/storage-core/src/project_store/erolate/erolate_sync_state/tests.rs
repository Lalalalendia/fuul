use super::{settle_in, state, CatalogBook};
use crate::project_store::erolate::erolate_schema;
use rusqlite::Connection;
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
            "fuul-erolate-sync-{}-{nonce}",
            std::process::id()
        ));
        fs::create_dir(&root).unwrap();
        Self(root.canonicalize().unwrap())
    }

    fn ledger(&self) -> Connection {
        let legacy = Connection::open_in_memory().unwrap();
        erolate_schema::initialize(&self.0, &legacy).unwrap();
        let db = erolate_schema::writable(&self.0, false).unwrap();
        db.execute_batch(
            "INSERT INTO erolate_links(id,rulate_account_id,erolate_user_id,last_sync_at)
                VALUES(1,7,559,'old'),(2,8,560,'other');
             INSERT INTO erolate_books VALUES(1,20,'Original',1,1),(1,21,'Missing',1,0),
                (2,30,'Foreign',1,0);
             INSERT INTO erolate_matches(link_id,project_id,book_id,origin) VALUES(1,2,20,'manual');
             INSERT INTO erolate_ad_log(link_id,project_id,rulate_chapter_id,erolate_book_id,html_hash,status)
                VALUES(1,2,10,20,'old','review');",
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

fn rows() -> Vec<CatalogBook> {
    vec![
        CatalogBook {
            book_id: 20,
            title: "Revised".into(),
        },
        CatalogBook {
            book_id: 22,
            title: "New".into(),
        },
    ]
}

#[test]
fn merge_keeps_missing_and_full_review_preserves_history() {
    let root = Scratch::new();
    let mut db = root.ledger();
    let before = state(&db, 7, 1).unwrap();
    let foreign = state(&db, 8, 2).unwrap();
    let fingerprint = before["fingerprint"].as_str().unwrap();
    let tx = db.transaction().unwrap();
    let result = settle_in(&tx, 7, 1, fingerprint, &rows(), false).unwrap();
    assert_eq!(result["status"], "CATALOG_MERGED");
    tx.commit().unwrap();
    let merged = state(&db, 7, 1).unwrap();
    assert_eq!(merged["books"].as_array().unwrap().len(), 3);
    assert_eq!(merged["books"][0]["excluded"], 1);
    assert_eq!(merged["books"][1]["active"], 1);
    assert_eq!(merged["link"]["last_sync_at"], "old");
    let tx = db.transaction().unwrap();
    assert!(settle_in(&tx, 7, 1, fingerprint, &rows(), true).is_err());
    let result = settle_in(
        &tx,
        7,
        1,
        merged["fingerprint"].as_str().unwrap(),
        &rows(),
        true,
    )
    .unwrap();
    assert_eq!(result["status"], "CATALOG_SYNCED");
    tx.commit().unwrap();
    let after = state(&db, 7, 1).unwrap();
    assert_eq!(after["books"][1]["active"], 0);
    assert_ne!(after["link"]["last_sync_at"], "old");
    assert_eq!(state(&db, 8, 2).unwrap(), foreign);
    let history: (String, String) = db
        .query_row(
            "SELECT origin,status FROM erolate_matches m JOIN erolate_ad_log a
             ON a.link_id=m.link_id AND a.project_id=m.project_id",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .unwrap();
    assert_eq!(history, ("manual".into(), "review".into()));
}

#[test]
fn empty_duplicate_and_foreign_are_refused_without_changes() {
    let root = Scratch::new();
    let mut db = root.ledger();
    let before = state(&db, 7, 1).unwrap();
    let expected = before["fingerprint"].as_str().unwrap();
    let tx = db.transaction().unwrap();
    assert!(settle_in(&tx, 7, 1, expected, &[], true).is_err());
    let duplicate = vec![rows()[0].clone(), rows()[0].clone()];
    assert!(settle_in(&tx, 7, 1, expected, &duplicate, true).is_err());
    assert!(settle_in(&tx, 8, 1, expected, &rows(), true).is_err());
    assert_eq!(state(&tx, 7, 1).unwrap(), before);
    tx.commit().unwrap();
}
