//! Change only the local access account, retaining the book and its history.
use super::{
    catalog_selection::{backup, check_queue, external_path},
    session::FixtureWriteSession,
};
use crate::{
    project_store::{base::one, catalog_ops},
    Result,
};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::path::Path;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Change {
    project: i64,
    book: i64,
    old: i64,
    new: i64,
}

fn positive(v: &Value, key: &str) -> Result<i64> {
    v[key]
        .as_i64()
        .filter(|n| *n > 0)
        .ok_or_else(|| format!("invalid {key}").into())
}

impl Change {
    fn new(input: &Value) -> Result<Self> {
        let old = input["expected_account"]
            .as_i64()
            .filter(|n| *n >= 0)
            .ok_or("missing previous account")?;
        if input["access_confirmed"] != true {
            return Err("confirm access to the same Rulate book first".into());
        }
        Ok(Self {
            project: positive(&input["selection"], "project_id")?,
            book: positive(&input["selection"], "rulate_id")?,
            old,
            new: positive(input, "account")?,
        })
    }
}

fn selected(root: &Path, input: &Value) -> Result<()> {
    let portfolio = catalog_ops::portfolio(root, external_path(input)?)?;
    let wanted = &input["selection"];
    let keys = [
        "key",
        "project_id",
        "rulate_id",
        "china_book_id",
        "catalog",
        "catalog_db_path",
        "catalog_created_at",
        "catalog_cn_title",
    ];
    let valid = portfolio["books"].as_array().is_some_and(|rows| {
        rows.iter().any(|row| {
            row["needs_review"] == false && keys.iter().all(|key| row[*key] == wanted[*key])
        })
    });
    if !valid {
        return Err("catalog selection changed or requires manual review".into());
    }
    Ok(())
}

fn identity(conn: &Connection, change: Change) -> Result<()> {
    let row = one(
        conn,
        "SELECT COALESCE(account_id,0) AS account_id,rulate_book_id,rulate_url
         FROM projects WHERE id=?1",
        [change.project],
    )?;
    let account: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM rulate_accounts WHERE id=?1 AND site_user_id>0)",
        [change.new],
        |r| r.get(0),
    )?;
    if !account
        || row["account_id"] != change.old
        || row["rulate_book_id"] != change.book
        || catalog_ops::rulate_id(row["rulate_url"].as_str().unwrap_or("")) != change.book
    {
        return Err("project, book or account changed".into());
    }
    Ok(())
}

fn pending(conn: &Connection, project: i64) -> Result<()> {
    let unfinished: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM source_chapters c JOIN project_sources s
          ON s.id=c.project_source_id WHERE s.project_id=?1
          AND (c.publish_status='publishing' OR c.publish_error LIKE 'RULATE_CREATE_UNCERTAIN%'
            OR c.translation_status='translating'))
         OR EXISTS(SELECT 1 FROM boosty_posts WHERE project_id=?1
           AND status IN ('publishing','uncertain'))
         OR EXISTS(SELECT 1 FROM chapter_ads a WHERE a.last_error LIKE 'AD_WRITE_UNCERTAIN%'
           AND (a.owner_project_id=?1 OR EXISTS(SELECT 1 FROM chapter_ad_projects m
             WHERE m.chapter_ad_id=a.id AND m.advertised_project_id=?1)))",
        [project],
        |r| r.get(0),
    )?;
    if unfinished {
        return Err("resolve unfinished publication or advertisement first".into());
    }
    let campaign: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM rulate_ad_campaigns WHERE project_id=?1
         AND status NOT IN ('cancelled','completed','expired')
         AND (status<>'active' OR date(end_date) IS NULL
           OR date(end_date)>=date('now','localtime')))",
        [project],
        |r| r.get(0),
    )?;
    if campaign {
        return Err("finish active or uncertain paid advertising first".into());
    }
    Ok(())
}

fn discovery_conflict(conn: &Connection, change: Change) -> Result<()> {
    let conflict: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM rulate_source_discovery
         WHERE account_id=?1 AND rulate_book_id=?2
           AND project_id IS NOT NULL AND project_id<>?3)",
        params![change.new, change.book, change.project],
        |r| r.get(0),
    )?;
    if conflict {
        return Err("new account has a conflicting discovery link".into());
    }
    Ok(())
}

fn review(conn: &Connection, change: Change) -> Result<()> {
    identity(conn, change)?;
    pending(conn, change.project)?;
    discovery_conflict(conn, change)
}

fn discoveries(conn: &Connection, change: Change) -> Result<()> {
    // Keep old observations and their original observer. Only the live link moves.
    conn.execute(
        "UPDATE rulate_source_discovery SET project_id=NULL WHERE project_id=?1
         AND account_id<>?2",
        params![change.project, change.new],
    )?;
    conn.execute(
        "UPDATE rulate_source_discovery SET project_id=?1
         WHERE account_id=?2 AND rulate_book_id=?3 AND project_id IS NULL",
        params![change.project, change.new, change.book],
    )?;
    Ok(())
}

fn invalidate_ads(conn: &Connection, change: Change) -> Result<usize> {
    conn.execute(
        "UPDATE rulate_accounts SET ads_settings_revision=ads_settings_revision+1,
         updated_at=CURRENT_TIMESTAMP WHERE id IN (?1,?2)",
        params![change.old, change.new],
    )?;
    Ok(conn.execute(
        "UPDATE chapter_ads SET needs_regen=1,updated_at=CURRENT_TIMESTAMP
         WHERE needs_regen=0 AND (owner_project_id IN
           (SELECT id FROM projects WHERE account_id IN (?1,?2))
           OR id IN (SELECT chapter_ad_id FROM chapter_ad_projects WHERE advertised_project_id=?3))",
        params![change.old, change.new, change.project],
    )?)
}

fn apply(conn: &Connection, change: Change) -> Result<usize> {
    review(conn, change)?;
    let count = conn.execute(
        "UPDATE projects SET account_id=?1,updated_at=CURRENT_TIMESTAMP
         WHERE id=?2 AND COALESCE(account_id,0)=?3 AND rulate_book_id=?4",
        params![change.new, change.project, change.old, change.book],
    )?;
    if count != 1 {
        return Err("project account update lost".into());
    }
    discoveries(conn, change)?;
    invalidate_ads(conn, change)
}

impl FixtureWriteSession {
    pub fn change_catalog_account(&mut self, input: &Value) -> Result<Value> {
        if !self.writes_available() || input["consent"] != "CHANGE_BOOK_ACCESS_ACCOUNT" {
            return Err("account assignment not admitted".into());
        }
        let change = Change::new(input)?;
        selected(&self.root, input)?;
        identity(&self.store.conn, change)?;
        if change.old == change.new {
            return Ok(json!({"saved":true,"changed":0,"id":change.project,"account":change.new}));
        }
        check_queue(&self.store.conn, &self.root)?;
        review(&self.store.conn, change)?;
        let backup_path = backup(&self.root)?;
        selected(&self.root, input)?;
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let marked = apply(&tx, change)?;
        tx.commit()?;
        Ok(
            json!({"saved":true,"changed":1,"id":change.project,"account":change.new,
            "ads_marked":marked,"backup":backup_path}),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE rulate_accounts(id INTEGER,site_user_id INTEGER,
                ads_settings_revision INTEGER,updated_at TEXT);
             INSERT INTO rulate_accounts VALUES(1,101,0,''),(2,102,0,''),(3,103,0,'');
             CREATE TABLE projects(id INTEGER,account_id INTEGER,rulate_book_id INTEGER,
                rulate_url TEXT,title_ru TEXT,updated_at TEXT);
             INSERT INTO projects VALUES(7,1,77,'https://tl.rulate.ru/book/77','Original',''),
                (8,1,88,'https://tl.rulate.ru/book/88','Other',''),
                (9,3,99,'https://tl.rulate.ru/book/99','Foreign','');
             CREATE TABLE project_sources(id INTEGER,project_id INTEGER);
             INSERT INTO project_sources VALUES(1,7);
             CREATE TABLE source_chapters(project_source_id INTEGER,publish_status TEXT,
                publish_error TEXT,translation_status TEXT,translated_text TEXT);
             INSERT INTO source_chapters VALUES(1,'published','','translated','Keep me');
             CREATE TABLE boosty_posts(project_id INTEGER,status TEXT);
             CREATE TABLE chapter_ads(id INTEGER,owner_project_id INTEGER,last_error TEXT,
                needs_regen INTEGER,updated_at TEXT);
             INSERT INTO chapter_ads VALUES(1,7,'',0,''),(2,8,'',0,''),(3,9,'',0,'');
             CREATE TABLE chapter_ad_projects(chapter_ad_id INTEGER,advertised_project_id INTEGER);
             INSERT INTO chapter_ad_projects VALUES(3,7);
             CREATE TABLE rulate_ad_campaigns(project_id INTEGER,account_id INTEGER,
                status TEXT,end_date TEXT);
             INSERT INTO rulate_ad_campaigns VALUES(7,1,'completed','2020-01-01');
             CREATE TABLE rulate_source_discovery(account_id INTEGER,project_id INTEGER,
                rulate_book_id INTEGER,source_url TEXT);
             INSERT INTO rulate_source_discovery VALUES(1,7,77,'old'),(2,NULL,77,'new');",
        )
        .unwrap();
        conn
    }

    fn change() -> Change {
        Change {
            project: 7,
            book: 77,
            old: 1,
            new: 2,
        }
    }

    #[test]
    fn moves_access_not_content_or_campaign_history() {
        let mut conn = fixture();
        let tx = conn.transaction().unwrap();
        assert_eq!(apply(&tx, change()).unwrap(), 3);
        tx.commit().unwrap();
        let project = one(&conn, "SELECT * FROM projects WHERE id=7", []).unwrap();
        assert_eq!(project["account_id"], 2);
        assert_eq!(project["title_ru"], "Original");
        let chapter = one(&conn, "SELECT * FROM source_chapters", []).unwrap();
        assert_eq!(chapter["translated_text"], "Keep me");
        let campaign = one(&conn, "SELECT * FROM rulate_ad_campaigns", []).unwrap();
        assert_eq!(campaign["account_id"], 1);
        let old = one(
            &conn,
            "SELECT * FROM rulate_source_discovery WHERE account_id=1",
            [],
        )
        .unwrap();
        assert!(old["project_id"].is_null());
        assert_eq!(old["source_url"], "old");
        let new = one(
            &conn,
            "SELECT * FROM rulate_source_discovery WHERE account_id=2",
            [],
        )
        .unwrap();
        assert_eq!(new["project_id"], 7);
        assert!(apply(&conn, change()).is_err());
    }

    #[test]
    fn unfinished_and_conflicting_assignments_fail_before_mutation() {
        let conn = fixture();
        conn.execute(
            "UPDATE source_chapters SET publish_error='RULATE_CREATE_UNCERTAIN'",
            [],
        )
        .unwrap();
        assert!(apply(&conn, change()).is_err());
        conn.execute("UPDATE source_chapters SET publish_error=''", [])
            .unwrap();
        conn.execute(
            "UPDATE rulate_ad_campaigns SET status='active',end_date='2099-01-01'",
            [],
        )
        .unwrap();
        assert!(apply(&conn, change()).is_err());
        conn.execute("UPDATE rulate_ad_campaigns SET status='completed'", [])
            .unwrap();
        conn.execute(
            "UPDATE rulate_source_discovery SET project_id=9 WHERE account_id=2",
            [],
        )
        .unwrap();
        assert!(apply(&conn, change()).is_err());
        let project = one(&conn, "SELECT * FROM projects WHERE id=7", []).unwrap();
        assert_eq!(project["account_id"], 1);
    }
}
