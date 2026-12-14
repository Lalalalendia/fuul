//! Local registration behind the existing disposable write lease.
//! Never change an existing login's identity or reassign a book.
use super::session::FixtureWriteSession;
use crate::Result;
use rusqlite::params;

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

impl FixtureWriteSession {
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
    use super::public_id;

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
