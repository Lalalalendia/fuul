//! Manual catalog association. No site requests, source replacements or account transfers.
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

const IDENTITY: [&str; 8] = [
    "key",
    "project_id",
    "china_book_id",
    "catalog",
    "catalog_db_path",
    "catalog_created_at",
    "catalog_cn_title",
    "rulate_id",
];

fn field<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn id(row: &Value, key: &str) -> i64 {
    row[key].as_i64().unwrap_or(0)
}

#[derive(Debug, PartialEq, Eq)]
struct Target {
    account: i64,
    remote: i64,
    allow_create: bool,
}

impl Target {
    fn new(input: &Value) -> Result<Self> {
        let account = id(input, "account");
        let url = field(input, "url").trim();
        let remote = catalog_ops::rulate_id(url);
        if account <= 0
            || remote <= 0
            || url.trim_end_matches('/') != format!("https://tl.rulate.ru/book/{remote}")
        {
            return Err("select an account and exact canonical Rulate book URL".into());
        }
        let allow_create = input["allow_create"]
            .as_bool()
            .ok_or("missing explicit creation choice")?;
        Ok(Self {
            account,
            remote,
            allow_create,
        })
    }

    fn url(&self) -> String {
        format!("https://tl.rulate.ru/book/{}", self.remote)
    }
}

#[derive(Debug, PartialEq, Eq)]
struct Original {
    kind: String,
    path: String,
    book: i64,
    created: String,
    cn: String,
    title: String,
    project: i64,
}

fn selected<'a>(snapshot: &'a Value, input: &Value) -> Result<&'a Value> {
    let rows = snapshot["books"].as_array().ok_or("missing catalog")?;
    let row = rows
        .iter()
        .find(|row| row["key"] == input["selection"]["key"])
        .ok_or("catalog selection disappeared")?;
    if IDENTITY
        .iter()
        .any(|key| row[*key] != input["selection"][*key])
    {
        return Err("catalog selection changed; refresh".into());
    }
    Ok(row)
}

fn original(row: &Value, details: &Value, target: &Target) -> Result<Original> {
    let kind = field(row, "catalog");
    let book = id(row, "china_book_id");
    if !matches!(kind, "full" | "standalone" | "external") || book <= 0 {
        return Err("select a catalog original".into());
    }
    let created = field(row, "catalog_created_at");
    let cn = field(row, "catalog_cn_title");
    if id(details, "id") != book
        || field(details, "created_at") != created
        || field(details, "cn_title") != cn
    {
        return Err("catalog book identity changed".into());
    }
    if field(details, "rulate_status")
        .trim()
        .eq_ignore_ascii_case("taken")
    {
        return Err("catalog marks book as belonging to another translator".into());
    }
    let remote_url = field(details, "rulate_url").trim();
    if !remote_url.is_empty() && catalog_ops::rulate_id(remote_url) != target.remote {
        return Err("Rulate ID conflicts with catalog URL".into());
    }
    let known = id(row, "rulate_id");
    if known > 0 && known != target.remote {
        return Err("Rulate ID conflicts with selected book".into());
    }
    let title = ["ru_title", "cn_title", "en_title"]
        .iter()
        .map(|key| field(details, key).trim())
        .find(|title| !title.is_empty())
        .ok_or("catalog book has no title")?;
    if title.chars().count() > 500 || title.chars().any(char::is_control) {
        return Err("invalid catalog title".into());
    }
    Ok(Original {
        kind: kind.into(),
        path: field(row, "catalog_db_path").into(),
        book,
        created: created.into(),
        cn: cn.into(),
        title: title.into(),
        project: id(row, "project_id"),
    })
}

fn check_portfolio(snapshot: &Value, book: &Original, target: &Target) -> Result<()> {
    for row in snapshot["books"].as_array().ok_or("missing catalog")? {
        let project = id(row, "project_id");
        if project <= 0 || id(row, "rulate_id") != target.remote {
            continue;
        }
        let other = id(row, "china_book_id");
        if other > 0
            && (other != book.book
                || field(row, "catalog") != book.kind
                || field(row, "catalog_db_path") != book.path)
        {
            return Err("project already associated with another original".into());
        }
    }
    Ok(())
}

fn read_original(root: &Path, input: &Value, target: &Target) -> Result<Original> {
    let external = external_path(input)?;
    let snapshot = catalog_ops::portfolio(root, external)?;
    let row = selected(&snapshot, input)?;
    let details = catalog_ops::details(
        root,
        id(row, "china_book_id"),
        field(row, "catalog"),
        external,
        1,
    )?
    .ok_or("catalog original unavailable")?;
    let book = original(row, &details, target)?;
    check_portfolio(&snapshot, &book, target)?;
    Ok(book)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Binding {
    Create,
    Attach(i64),
    Already(i64),
}

fn project(conn: &Connection, target: &Target, original: &Original) -> Result<i64> {
    let owner: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM rulate_accounts WHERE id=?1)",
        [target.account],
        |r| r.get(0),
    )?;
    if !owner {
        return Err("selected account unavailable".into());
    }
    let existing = one(
        conn,
        "SELECT id,account_id,rulate_url FROM projects WHERE rulate_book_id=?1",
        [target.remote],
    )?;
    let project = id(&existing, "id");
    if project > 0
        && (id(&existing, "account_id") != target.account
            || catalog_ops::rulate_id(field(&existing, "rulate_url")) != target.remote)
    {
        return Err("existing project belongs to another account or has conflicting URL".into());
    }
    if original.project > 0 && original.project != project {
        return Err("selected project changed".into());
    }
    Ok(project)
}

fn review(conn: &Connection, target: &Target, book: &Original) -> Result<Binding> {
    let project = project(conn, target, book)?;
    let pair = one(
        conn,
        "SELECT project_id,catalog_created_at,catalog_cn_title FROM book_catalog_links
         WHERE catalog_kind=?1 AND catalog_path=?2 AND catalog_book_id=?3",
        params![book.kind, book.path, book.book],
    )?;
    if !pair.is_null() {
        if project <= 0
            || id(&pair, "project_id") != project
            || field(&pair, "catalog_created_at") != book.created
            || field(&pair, "catalog_cn_title") != book.cn
        {
            return Err("original already linked or catalog identity reused".into());
        }
        return Ok(Binding::Already(project));
    }
    if project > 0 {
        let occupied: bool = conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM book_catalog_links WHERE project_id=?1)",
            [project],
            |r| r.get(0),
        )?;
        if occupied {
            return Err("project already has another explicit original".into());
        }
        return Ok(Binding::Attach(project));
    }
    if !target.allow_create {
        return Err("project not found; explicitly allow creation".into());
    }
    Ok(Binding::Create)
}

fn apply(conn: &Connection, target: &Target, book: &Original, binding: Binding) -> Result<i64> {
    if review(conn, target, book)? != binding {
        return Err("binding changed during review".into());
    }
    let project = match binding {
        Binding::Already(project) => return Ok(project),
        Binding::Attach(project) => project,
        Binding::Create => {
            conn.execute(
                "INSERT INTO projects(rulate_book_id,rulate_url,title_ru,rulate_chapter_count,account_id)
                 VALUES(?1,?2,?3,0,?4)",
                params![target.remote, target.url(), book.title, target.account],
            )?;
            conn.last_insert_rowid()
        }
    };
    conn.execute(
        "INSERT INTO book_catalog_links(catalog_kind,catalog_path,catalog_book_id,
         catalog_created_at,catalog_cn_title,project_id) VALUES(?1,?2,?3,?4,?5,?6)",
        params![
            book.kind,
            book.path,
            book.book,
            book.created,
            book.cn,
            project
        ],
    )?;
    Ok(project)
}

impl FixtureWriteSession {
    pub fn bind_catalog_original(&mut self, input: &Value) -> Result<Value> {
        if !self.writes_available() || input["consent"] != "BIND_CATALOG_ORIGINAL" {
            return Err("catalog binding not admitted".into());
        }
        let target = Target::new(input)?;
        let book = read_original(&self.root, input, &target)?;
        let binding = review(&self.store.conn, &target, &book)?;
        if let Binding::Already(project) = binding {
            return Ok(json!({"saved":true,"changed":0,"id":project,"account":target.account}));
        }
        check_queue(&self.store.conn, &self.root)?;
        let backup_path = backup(&self.root)?;
        if book != read_original(&self.root, input, &target)? {
            return Err("original changed during backup".into());
        }
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let project = apply(&tx, &target, &book, binding)?;
        tx.commit()?;
        Ok(
            json!({"saved":true,"changed":1,"id":project,"account":target.account,
            "created":binding==Binding::Create,"backup":backup_path}),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> Connection {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE rulate_accounts(id INTEGER PRIMARY KEY);
             INSERT INTO rulate_accounts VALUES(1),(2);
             CREATE TABLE projects(id INTEGER PRIMARY KEY,rulate_book_id INTEGER UNIQUE,
             rulate_url TEXT UNIQUE,title_ru TEXT,rulate_chapter_count INTEGER,account_id INTEGER);
             INSERT INTO projects VALUES(1,11,'https://tl.rulate.ru/book/11','Existing',44,1);
             CREATE TABLE book_catalog_links(catalog_kind TEXT,catalog_path TEXT,catalog_book_id INTEGER,
             catalog_created_at TEXT,catalog_cn_title TEXT,project_id INTEGER UNIQUE,
             PRIMARY KEY(catalog_kind,catalog_path,catalog_book_id));",
        )
        .unwrap();
        conn
    }

    fn book() -> Original {
        Original {
            kind: "external".into(),
            path: "/catalog.sqlite3".into(),
            book: 42,
            created: "old".into(),
            cn: "Original".into(),
            title: "Catalog title".into(),
            project: 0,
        }
    }

    #[test]
    fn exact_attachment_preserves_existing_project_and_is_idempotent() {
        let conn = fixture();
        let original = book();
        let mut target = Target {
            account: 1,
            remote: 11,
            allow_create: false,
        };
        assert_eq!(
            review(&conn, &target, &original).unwrap(),
            Binding::Attach(1)
        );
        assert_eq!(
            apply(&conn, &target, &original, Binding::Attach(1)).unwrap(),
            1
        );
        assert_eq!(
            review(&conn, &target, &original).unwrap(),
            Binding::Already(1)
        );
        let stored = one(&conn, "SELECT * FROM projects WHERE id=1", []).unwrap();
        assert_eq!(stored["title_ru"], "Existing");
        assert_eq!(stored["rulate_chapter_count"], 44);
        target.account = 2;
        assert!(review(&conn, &target, &original).is_err());
        let mut reused = original;
        reused.created = "new".into();
        target.account = 1;
        assert!(review(&conn, &target, &reused).is_err());
        reused.book = 43;
        assert!(review(&conn, &target, &reused).is_err());
    }

    #[test]
    fn creation_requires_explicit_choice_and_transaction_rollback() {
        let mut conn = fixture();
        let original = book();
        let mut target = Target {
            account: 1,
            remote: 12,
            allow_create: false,
        };
        assert!(review(&conn, &target, &original).is_err());
        target.allow_create = true;
        {
            let tx = conn.transaction().unwrap();
            assert!(apply(&tx, &target, &original, Binding::Create).is_ok());
        }
        assert_eq!(review(&conn, &target, &original).unwrap(), Binding::Create);
        let tx = conn.transaction().unwrap();
        let project = apply(&tx, &target, &original, Binding::Create).unwrap();
        tx.commit().unwrap();
        assert_eq!(
            review(&conn, &target, &original).unwrap(),
            Binding::Already(project)
        );
    }
}
