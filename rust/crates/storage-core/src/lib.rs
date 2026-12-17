//! M06 candidate: read-only access to the original SQLite format.
//! Read-only inspection and isolated backup staging; no migration or restore.
pub mod archive;
mod monitor_journal;
#[path = "snapshot/session_close.rs"]
pub mod session_close;
pub mod snapshot;
use rusqlite::{types::ValueRef, Connection, OpenFlags};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::{error::Error, fs, path::Path, time::Duration};

pub type Result<T> = std::result::Result<T, Box<dyn Error>>;
pub const CORE_DATABASES: &[&str] = &[
    "projects.sqlite3",
    "diagnostics.sqlite3",
    "source_parser/china_projects.db",
    "gemini/rpd_ledger.sqlite3",
];

fn open_read_only(path: &Path) -> Result<Connection> {
    let conn = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    conn.busy_timeout(Duration::from_secs(2))?;
    conn.pragma_update(None, "query_only", true)?;
    Ok(conn)
}

fn ddl_line(row: &[Option<String>; 4]) -> Result<String> {
    let fields = row
        .iter()
        .map(serde_json::to_string)
        .collect::<std::result::Result<Vec<_>, _>>()?;
    Ok(format!("[{}]\n", fields.join(", ")))
}

pub fn schema_version(path: &Path) -> Result<Option<Value>> {
    if !path.is_file() {
        return Ok(None);
    }
    let conn = open_read_only(path)?;
    let cookie: i64 = conn.query_row("PRAGMA schema_version", [], |row| row.get(0))?;
    let mut statement = conn.prepare(
        "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name, tbl_name",
    )?;
    let mut rows = statement.query([])?;
    let mut digest = Sha256::new();
    while let Some(row) = rows.next()? {
        let fields: [Option<String>; 4] = [row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?];
        digest.update(ddl_line(&fields)?.as_bytes());
    }
    Ok(Some(
        json!({"cookie": cookie, "ddl": format!("{:x}", digest.finalize())}),
    ))
}

pub fn current_state(data_dir: &Path, build: &str) -> Result<Value> {
    let mut schemas = Map::new();
    for rel in CORE_DATABASES {
        schemas.insert(
            (*rel).to_owned(),
            schema_version(&data_dir.join(rel))?.unwrap_or(Value::Null),
        );
    }
    Ok(json!({"version": 1, "build": build, "core_schema": schemas}))
}

/// Caller supplies the build identity; this module never writes the marker.
pub fn backup_decision(current: &Value, old: Option<&Value>) -> (bool, &'static str) {
    let Some(old) = old else {
        return (true, "нет подтверждения предыдущего успешного запуска");
    };
    let valid_version = old
        .get("version")
        .is_some_and(|v| v.as_f64() == Some(1.0) || v.as_bool() == Some(true));
    if !valid_version {
        return (true, "неизвестная версия отметки о запуске");
    }
    if old.get("build") != current.get("build") {
        return (true, "изменились исполняемые модули");
    }
    if old.get("core_schema") != current.get("core_schema") {
        return (true, "изменилась схема одной из основных баз");
    }
    (false, "код и основные схемы не изменились")
}

pub fn inspect_startup(data_dir: &Path, build: &str) -> Result<Value> {
    let state = current_state(data_dir, build)?;
    let marker = fs::read_to_string(data_dir.join("db_backups/.startup_backup_guard.json"))
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok());
    let (needed, reason) = backup_decision(&state, marker.as_ref());
    Ok(json!({"state": state, "needed": needed, "reason": reason}))
}

fn sqlite_value(value: ValueRef<'_>) -> Result<Value> {
    match value {
        ValueRef::Null => Ok(Value::Null),
        ValueRef::Integer(n) => Ok(json!(n)),
        ValueRef::Real(n) => serde_json::Number::from_f64(n)
            .map(Value::Number)
            .ok_or_else(|| "non-finite SQLite REAL".into()),
        ValueRef::Text(bytes) => Ok(json!(std::str::from_utf8(bytes)?)),
        ValueRef::Blob(_) => Err("unexpected BLOB in source_chapters; typed codec required".into()),
    }
}

/// Preserve actual columns, NULLs, source ownership and ascending chapter index.
pub fn list_source_chapters(db_path: &Path, source_id: i64) -> Result<Vec<Value>> {
    let conn = open_read_only(db_path)?;
    let mut stmt = conn.prepare(
        "SELECT * FROM source_chapters WHERE project_source_id = ? ORDER BY chapter_index ASC",
    )?;
    let names = stmt
        .column_names()
        .iter()
        .map(|x| (*x).to_owned())
        .collect::<Vec<_>>();
    let mut rows = stmt.query([source_id])?;
    let mut output = Vec::new();
    while let Some(row) = rows.next()? {
        let mut obj = Map::new();
        for (i, name) in names.iter().enumerate() {
            obj.insert(name.clone(), sqlite_value(row.get_ref(i)?)?);
        }
        output.push(Value::Object(obj));
    }
    Ok(output)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_python_ddl_line() {
        let row = [
            Some("table".into()),
            Some("中文 \"Тест\"".into()),
            Some("line\n\t\u{001c}".into()),
            None,
        ];
        assert_eq!(
            ddl_line(&row).unwrap(),
            "[\"table\", \"中文 \\\"Тест\\\"\", \"line\\n\\t\\u001c\", null]\n"
        );
    }
    #[test]
    fn backup_decision_precedence() {
        let state = json!({"version":1,"build":"a","core_schema":{"projects.sqlite3":null}});
        assert!(backup_decision(&state, None).0);
        assert!(backup_decision(&state, Some(&json!({"version":2})))
            .1
            .contains("версия"));
        assert!(
            backup_decision(&state, Some(&json!({"version":1,"build":"b"})))
                .1
                .contains("модули")
        );
        assert!(
            backup_decision(&state, Some(&json!({"version":1,"build":"a"})))
                .1
                .contains("схема")
        );
        assert!(!backup_decision(&state, Some(&state)).0);
    }
    #[test]
    fn missing_file_does_not_get_created() {
        let root = std::env::temp_dir().join(format!(
            "fuul-missing-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        assert!(!root.exists());
        let state = current_state(&root, "build").unwrap();
        assert_eq!(state["core_schema"]["projects.sqlite3"], Value::Null);
        assert!(inspect_startup(&root, "build").unwrap()["needed"]
            .as_bool()
            .unwrap());
        assert!(list_source_chapters(&root.join("projects.sqlite3"), 1).is_err());
        assert!(!root.exists());
    }
}

pub mod backup_policy;
pub mod epub_project;
pub mod key_settings;
pub mod project_store;
pub mod quality_store;
pub mod queue;
pub mod restore;
pub mod rpd_ledger;
mod rpd_pool;
mod settings_io;
mod workspace_keys;
pub mod workspace_profile;
pub mod legacy_schema;
