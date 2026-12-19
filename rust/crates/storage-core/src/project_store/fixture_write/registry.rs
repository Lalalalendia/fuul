//! Local registration behind the existing disposable write lease.
//! Never change an existing login's identity or reassign a book.
use super::session::FixtureWriteSession;
use crate::Result;
use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
use serde_json::{json, Value};
use std::collections::BTreeSet;

fn public_id(url: &str, kind: &str) -> Result<i64> {
    let prefix = format!("https://tl.rulate.ru/{kind}/");
    let id = url
        .trim()
        .strip_prefix(&prefix)
        .ok_or("expected canonical Rulate URL")?
        .trim_end_matches('/');
    let number: i64 = id.parse()?;
    if number <= 0 || number.to_string() != id {
        return Err("invalid Rulate identity".into());
    }
    Ok(number)
}

fn bounded(value: &str, limit: usize, empty: bool) -> Result<&str> {
    let value = value.trim();
    if (!empty && value.is_empty())
        || value.chars().count() > limit
        || value.chars().any(char::is_control)
    {
        return Err("invalid registration field".into());
    }
    Ok(value)
}

fn insert_catalog(
    conn: &Connection,
    account: i64,
    site_id: i64,
    books: &[(i64, String)],
) -> Result<Value> {
    let owner: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM rulate_accounts WHERE id=?1 AND site_user_id=?2)",
        params![account, site_id],
        |r| r.get(0),
    )?;
    if !owner || account <= 0 || site_id <= 0 || books.is_empty() || books.len() > 20_000 {
        return Err("invalid account catalog".into());
    }
    let mut ids = BTreeSet::new();
    let (mut added, mut existing, mut foreign) = (0, 0, 0);
    for (book, title) in books {
        if *book <= 0 || !ids.insert(*book) {
            return Err("invalid or duplicate catalog book ID".into());
        }
        let title = bounded(title, 500, false)?;
        let prior: Option<i64> = conn
            .query_row(
                "SELECT COALESCE(account_id,0) FROM projects WHERE rulate_book_id=?1",
                [book],
                |r| r.get(0),
            )
            .optional()?;
        match prior {
            Some(id) if id == account => existing += 1,
            Some(_) => foreign += 1,
            None => {
                let url = format!("https://tl.rulate.ru/book/{book}");
                conn.execute(
                    "INSERT INTO projects(rulate_book_id,rulate_url,title_ru,rulate_chapter_count,account_id)
                     VALUES(?1,?2,?3,0,?4)",
                    params![book, url, title, account],
                )?;
                added += 1;
            }
        }
    }
    Ok(
        json!({"mode":"account_catalog","account_id":account,"observed":books.len(),
        "added":added,"existing":existing,"foreign":foreign}),
    )
}

impl FixtureWriteSession {
    /// Add verified catalog entries only. Missing or foreign books never change ownership/state.
    pub fn import_account_books(
        &mut self,
        account: i64,
        site_id: i64,
        books: &[(i64, String)],
    ) -> Result<Value> {
        if !self.writes_available() {
            return Err("profile recovery required".into());
        }
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let result = insert_catalog(&tx, account, site_id, books)?;
        tx.commit()?;
        Ok(result)
    }

    pub fn manage_workspace_keys(&self, input: &serde_json::Value) -> Result<serde_json::Value> {
        if !self.writes_available() {
            return Err("profile recovery required".into());
        }
        crate::workspace_keys::manage(&self.root, input)
    }

    /// Persist only a confirmed browser identity after a clean session close.
    pub fn confirm_rulate_login(&mut self, account: i64, login: &str, site_id: i64) -> Result<()> {
        if account <= 0 || site_id <= 0 || !self.writes_available() {
            return Err("invalid or blocked Rulate account".into());
        }
        let changed = self.store.conn.execute(
            "UPDATE rulate_accounts SET auth_status='authorized',
             last_auth=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
             WHERE id=?1 AND login=?2 AND site_user_id=?3",
            params![account, login, site_id],
        )?;
        if changed != 1 {
            return Err("Rulate account identity changed".into());
        }
        Ok(())
    }

    pub fn create_local_account(&mut self, url: &str, login: &str, agent: &str) -> Result<i64> {
        let site_id = public_id(url, "users")?;
        let login = bounded(login, 100, false)?;
        let agent = bounded(agent, 1024, true)?;
        // The common fixture write lease covers the check and existing
        // ProjectStore operation. Refuse its legacy upsert for duplicates.
        let exists: bool = self.store.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM rulate_accounts
             WHERE login=?1 COLLATE NOCASE OR site_user_id=?2)",
            params![login, site_id],
            |row| row.get(0),
        )?;
        if exists {
            return Err("account login or site identity already exists".into());
        }
        let url = format!("https://tl.rulate.ru/users/{site_id}");
        self.store.add_account(login, site_id, &url, agent)
    }

    pub fn create_local_project(
        &mut self,
        account: i64,
        url: &str,
        title: &str,
        count: i64,
    ) -> Result<i64> {
        let book = public_id(url, "book")?;
        let title = bounded(title, 500, false)?;
        if account <= 0 || !(0..=1_000_000).contains(&count) {
            return Err("invalid local project fields".into());
        }
        let exists: bool = self.store.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM projects WHERE rulate_book_id=?1)",
            [book],
            |row| row.get(0),
        )?;
        if exists {
            return Err("book already registered; no reassignment".into());
        }
        let url = format!("https://tl.rulate.ru/book/{book}");
        self.store.add_project(book, &url, title, account, count)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn catalog_adds_only_missing_books_and_rolls_back_invalid_batch() {
        let mut conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE rulate_accounts(id INTEGER,site_user_id INTEGER);
             INSERT INTO rulate_accounts VALUES(1,101),(2,102);
             CREATE TABLE projects(rulate_book_id INTEGER UNIQUE,rulate_url TEXT,title_ru TEXT,
                rulate_chapter_count INTEGER,account_id INTEGER);
             INSERT INTO projects VALUES(11,'old','Keep title',12,1),(12,'other','Foreign',5,2);",
        )
        .unwrap();
        let books = vec![
            (11, "Changed".into()),
            (12, "Foreign".into()),
            (13, "New".into()),
        ];
        assert!(insert_catalog(&conn, 1, 102, &books).is_err());
        {
            let tx = conn.transaction().unwrap();
            let bad = vec![(15, "Valid".into()), (16, "".into())];
            assert!(insert_catalog(&tx, 1, 101, &bad).is_err());
        }
        let result = insert_catalog(&conn, 1, 101, &books).unwrap();
        assert_eq!(result["added"], 1);
        assert_eq!(result["existing"], 1);
        assert_eq!(result["foreign"], 1);
        let repeat = insert_catalog(&conn, 1, 101, &books).unwrap();
        assert_eq!(repeat["added"], 0);
        let total: i64 = conn
            .query_row("SELECT COUNT(*) FROM projects", [], |r| r.get(0))
            .unwrap();
        assert_eq!(total, 3);
        let title: String = conn
            .query_row(
                "SELECT title_ru FROM projects WHERE rulate_book_id=11",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(title, "Keep title");
    }

    #[test]
    fn exact_public_identity() {
        assert_eq!(
            public_id("https://tl.rulate.ru/book/123/", "book").unwrap(),
            123
        );
        for url in [
            "https://tl.rulate.ru.evil.test/book/123",
            "https://tl.rulate.ru/book/0",
            "https://tl.rulate.ru/book/001",
            "https://tl.rulate.ru/book/123/4",
            "https://tl.rulate.ru/users/123",
        ] {
            assert!(public_id(url, "book").is_err());
        }
    }
}
