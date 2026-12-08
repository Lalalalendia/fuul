//! Existing-schema repository. A single connection owns writes. No implicit
//! migrations or schema creation. The application must own the offline profile.
use crate::{sqlite_value, Result};
use rusqlite::{params, Connection, OpenFlags, OptionalExtension, Params, TransactionBehavior};
use serde_json::{json, Map, Value};
use std::{collections::HashSet, path::Path, time::Duration};

pub struct ProjectStore {
    conn: Connection,
}

fn clean(s: &str) -> &str {
    s.trim_matches(|c: char| c.is_whitespace() || ('\u{001c}'..='\u{001f}').contains(&c))
}
fn require_id(id: i64) -> Result<()> {
    if id <= 0 {
        return Err("Некорректный идентификатор".into());
    }
    Ok(())
}
fn changed(n: usize, message: &str) -> Result<()> {
    if n != 1 {
        return Err(message.to_owned().into());
    }
    Ok(())
}
fn query<P: Params>(conn: &Connection, sql: &str, params: P) -> Result<Vec<Value>> {
    let mut stmt = conn.prepare(sql)?;
    let names = stmt
        .column_names()
        .iter()
        .map(|n| n.to_string())
        .collect::<Vec<_>>();
    let mut rows = stmt.query(params)?;
    let mut result = Vec::new();
    while let Some(row) = rows.next()? {
        let mut item = Map::new();
        for (i, name) in names.iter().enumerate() {
            item.insert(name.clone(), sqlite_value(row.get_ref(i)?)?);
        }
        result.push(Value::Object(item));
    }
    Ok(result)
}
fn one<P: Params>(conn: &Connection, sql: &str, params: P) -> Result<Value> {
    Ok(query(conn, sql, params)?
        .into_iter()
        .next()
        .unwrap_or(Value::Null))
}
impl ProjectStore {
    pub fn open_existing(path: &Path) -> Result<Self> {
        let conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
        conn.busy_timeout(Duration::from_secs(5))?;
        conn.pragma_update(None, "foreign_keys", true)?;
        // Fail early on unrelated or incompatible schemas. Never create tables.
        conn.prepare("SELECT account_id,is_pinned,lifecycle_status,translation_prompt_name,translation_prompt_text FROM projects LIMIT 0")?;
        conn.prepare("SELECT edited_source_text,translation_status,translated_text FROM source_chapters LIMIT 0")?;
        conn.prepare("SELECT project_id,original,rus,note FROM project_glossary LIMIT 0")?;
        Ok(Self { conn })
    }
    pub fn list_accounts(&self) -> Result<Vec<Value>> {
        query(&self.conn,"SELECT a.*,COUNT(p.id) AS project_count FROM rulate_accounts a LEFT JOIN projects p ON p.account_id=a.id GROUP BY a.id ORDER BY a.login COLLATE NOCASE ASC",[])
    }
    pub fn add_account(
        &mut self,
        login: &str,
        site_id: i64,
        url: &str,
        agent: &str,
    ) -> Result<i64> {
        let login = clean(login);
        if login.is_empty() || site_id <= 0 {
            return Err("Некорректный Rulate-аккаунт".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        tx.execute("INSERT INTO rulate_accounts(login,site_user_id,account_url,user_agent) VALUES(?,?,?,?) ON CONFLICT(login) DO UPDATE SET site_user_id=excluded.site_user_id,account_url=excluded.account_url,user_agent=excluded.user_agent,updated_at=CURRENT_TIMESTAMP",params![login,site_id,clean(url),clean(agent)])?;
        let id = tx.query_row(
            "SELECT id FROM rulate_accounts WHERE login=?",
            [login],
            |r| r.get(0),
        )?;
        tx.commit()?;
        Ok(id)
    }
    pub fn list_project_ids(&self, account: Option<i64>) -> Result<Vec<i64>> {
        let sql = if account.is_some() {
            "SELECT id FROM projects WHERE account_id=? ORDER BY id ASC"
        } else {
            "SELECT id FROM projects ORDER BY id ASC"
        };
        let mut stmt = self.conn.prepare(sql)?;
        let mut rows = match account {
            Some(id) => stmt.query([id.max(0)])?,
            None => stmt.query([])?,
        };
        let mut result = Vec::new();
        while let Some(row) = rows.next()? {
            let id: i64 = row.get(0)?;
            if id > 0 {
                result.push(id);
            }
        }
        Ok(result)
    }
    pub fn get_project(&self, id: i64) -> Result<Value> {
        one(&self.conn,"SELECT p.*,COALESCE(a.login,'') AS account_login,COALESCE(a.site_user_id,0) AS account_site_user_id FROM projects p LEFT JOIN rulate_accounts a ON a.id=p.account_id WHERE p.id=?",[id])
    }
    pub fn add_project(
        &mut self,
        book: i64,
        url: &str,
        title: &str,
        account: i64,
        count: i64,
    ) -> Result<i64> {
        if book <= 0 || clean(url).is_empty() || clean(title).is_empty() || account <= 0 {
            return Err("Некорректные данные проекта".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if tx
            .query_row("SELECT 1 FROM rulate_accounts WHERE id=?", [account], |r| {
                r.get::<_, i64>(0)
            })
            .optional()?
            .is_none()
        {
            return Err("Rulate-аккаунт не найден".into());
        }
        tx.execute("INSERT INTO projects(rulate_book_id,rulate_url,title_ru,rulate_chapter_count,account_id) VALUES(?,?,?,?,?)",params![book,clean(url),clean(title),count.max(0),account])?;
        let id = tx.last_insert_rowid();
        tx.commit()?;
        Ok(id)
    }
    pub fn set_pinned(&mut self, id: i64, pinned: bool) -> Result<()> {
        require_id(id)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let old: i64 = tx
            .query_row(
                "SELECT COALESCE(is_pinned,0) FROM projects WHERE id=?",
                [id],
                |r| r.get(0),
            )
            .optional()?
            .ok_or("Книга больше не найдена в базе")?;
        let flag = i64::from(pinned);
        if old != flag {
            tx.execute(
                "UPDATE projects SET is_pinned=? WHERE id=?",
                params![flag, id],
            )?;
        }
        tx.commit()?;
        Ok(())
    }
    pub fn set_lifecycle(&mut self, id: i64, status: &str) -> Result<()> {
        let status = clean(status).to_lowercase();
        if !matches!(status.as_str(), "active" | "completed" | "archive") {
            return Err("Некорректное состояние проекта".into());
        }
        changed(
            self.conn.execute(
                "UPDATE projects SET lifecycle_status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                params![status, id],
            )?,
            "Проект не найден",
        )
    }
    pub fn get_prompt(&self, id: i64) -> Result<Value> {
        let row=self.conn.query_row("SELECT COALESCE(translation_prompt_name,''),COALESCE(translation_prompt_text,'') FROM projects WHERE id=?",[id],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))).optional()?;
        let (name, text) = row.unwrap_or_default();
        Ok(json!({"name":name,"text":text}))
    }
    pub fn save_prompt(&mut self, id: i64, name: &str, text: &str) -> Result<()> {
        require_id(id)?;
        let text = clean(text);
        let name = clean(name);
        if text.is_empty() {
            return Err("Промпт проекта не может быть пустым".into());
        }
        changed(self.conn.execute("UPDATE projects SET translation_prompt_name=?,translation_prompt_text=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",params![if name.is_empty(){"__custom__"}else{name},text,id])?,"Проект не найден")
    }
    /// Stored source rows only. Full Python list_sources also deduplicates
    /// normalized URLs and appends a discovered-only row; that remains separate.
    pub fn stored_sources(&self, project: i64) -> Result<Vec<Value>> {
        query(&self.conn,"SELECT ps.*,scl.catalog_kind,scl.catalog_path AS catalog_db_path,scl.catalog_book_id,scl.catalog_created_at,scl.catalog_cn_title,scl.toc_anchor_count,scl.toc_anchor_hash FROM project_sources ps LEFT JOIN project_source_catalog_links scl ON scl.project_source_id=ps.id WHERE ps.project_id=? ORDER BY ps.toc_count DESC,ps.is_primary DESC,ps.id ASC",[project])
    }
    pub fn list_chapters(&self, source: i64) -> Result<Vec<Value>> {
        query(
            &self.conn,
            "SELECT * FROM source_chapters WHERE project_source_id=? ORDER BY chapter_index ASC",
            [source],
        )
    }
    pub fn get_chapter(&self, source: i64, index: i64) -> Result<Value> {
        one(
            &self.conn,
            "SELECT * FROM source_chapters WHERE project_source_id=? AND chapter_index=?",
            params![source, index],
        )
    }
    pub fn save_source_edit(&mut self, source: i64, index: i64, text: &str) -> Result<()> {
        require_id(source)?;
        require_id(index)?;
        if clean(text).is_empty() {
            return Err("Отредактированный текст пуст".into());
        }
        // Python len(str) counts Unicode codepoints, not UTF-8 bytes.
        changed(self.conn.execute("UPDATE source_chapters SET edited_source_text=?,edited_text_len=?,edited_at=CURRENT_TIMESTAMP,translation_status=CASE WHEN translated_text<>'' THEN 'stale' ELSE translation_status END,updated_at=CURRENT_TIMESTAMP WHERE project_source_id=? AND chapter_index=?",params![text,text.chars().count() as i64,source,index])?,"Source-глава не найдена")
    }
    pub fn set_auto_check(&mut self, source: i64, enabled: bool) -> Result<()> {
        require_id(source)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if enabled
            && tx
                .query_row(
                    "SELECT 1 FROM project_source_catalog_links WHERE project_source_id=?",
                    [source],
                    |r| r.get::<_, i64>(0),
                )
                .optional()?
                .is_some()
        {
            return Err(
                "Мониторинг оглавления внешнего каталога отключён: обновляйте его в China Manager"
                    .into(),
            );
        }
        let flag = i64::from(enabled);
        changed(tx.execute("UPDATE project_sources SET auto_check=?,next_check_at=CASE WHEN ?=1 THEN '' ELSE next_check_at END,updated_at=CURRENT_TIMESTAMP WHERE id=?",params![flag,flag,source])?,"Источник проекта не найден")?;
        tx.commit()?;
        Ok(())
    }
    pub fn list_glossary(&self, project: i64) -> Result<Vec<Value>> {
        query(&self.conn,"SELECT original,rus,note,updated_at FROM project_glossary WHERE project_id=? ORDER BY original COLLATE NOCASE ASC",[project])
    }
    pub fn replace_glossary(&mut self, project: i64, items: &[Value]) -> Result<usize> {
        // Match original first-occurrence deduplication, source-term trimming,
        // rus/translation fallback; replacement is a single transaction.
        let mut seen = HashSet::new();
        let mut rows = Vec::new();
        for item in items {
            let original = clean(item["original"].as_str().unwrap_or(""));
            if original.is_empty() || !seen.insert(original) {
                continue;
            }
            let rus = item["rus"]
                .as_str()
                .filter(|v| !v.is_empty())
                .or_else(|| item["translation"].as_str())
                .unwrap_or("");
            rows.push((original, rus, item["note"].as_str().unwrap_or("")));
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        tx.execute("DELETE FROM project_glossary WHERE project_id=?", [project])?;
        for (original, rus, note) in &rows {
            tx.execute(
                "INSERT INTO project_glossary(project_id,original,rus,note) VALUES(?,?,?,?)",
                params![project, original, rus, note],
            )?;
        }
        tx.commit()?;
        Ok(rows.len())
    }
}

mod chapter_ops;
pub use chapter_ops::PreparedTranslation;
mod source_ops;
pub use source_ops::{normalize_source_url, source_url_identity, SourceBinding};
mod automation_ops;

mod exchange_ops;

pub mod catalog_ops;
