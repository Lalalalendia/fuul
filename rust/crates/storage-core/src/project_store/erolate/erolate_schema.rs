//! Transactional additive migration into the original sidecar name.
//! The projects connection is read only for these operations.
use crate::Result;
use rusqlite::{params_from_iter, types::Value, Connection, OpenFlags, TransactionBehavior};
use std::{
    collections::BTreeSet,
    fs::{self, OpenOptions},
    path::{Path, PathBuf},
    time::Duration,
};

const MARKER: &str = "erolate_from_projects_v1";
const TABLES: [(&str, &[&str]); 4] = [
    (
        "erolate_links",
        &[
            "id",
            "rulate_account_id",
            "erolate_user_id",
            "erolate_login",
            "last_sync_at",
            "created_at",
        ],
    ),
    (
        "erolate_books",
        &["link_id", "book_id", "title", "active", "excluded"],
    ),
    (
        "erolate_matches",
        &["link_id", "project_id", "book_id", "origin", "matched_at"],
    ),
    (
        "erolate_ad_log",
        &[
            "link_id",
            "project_id",
            "rulate_chapter_id",
            "erolate_book_id",
            "html_hash",
            "status",
            "action",
            "last_error",
            "advertised_book_ids",
            "updated_at",
        ],
    ),
];

const DDL: &str = "
    CREATE TABLE IF NOT EXISTS erolate_links (
      id INTEGER PRIMARY KEY,
      rulate_account_id INTEGER NOT NULL,
      erolate_user_id INTEGER NOT NULL,
      erolate_login TEXT NOT NULL DEFAULT '',
      last_sync_at TEXT,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      UNIQUE(rulate_account_id, erolate_user_id)
    );
    CREATE TABLE IF NOT EXISTS erolate_books (
      link_id INTEGER NOT NULL REFERENCES erolate_links(id),
      book_id INTEGER NOT NULL,
      title TEXT NOT NULL,
      active INTEGER NOT NULL DEFAULT 1,
      excluded INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(link_id, book_id)
    );
    CREATE TABLE IF NOT EXISTS erolate_matches (
      link_id INTEGER NOT NULL REFERENCES erolate_links(id),
      project_id INTEGER NOT NULL,
      book_id INTEGER NOT NULL,
      origin TEXT NOT NULL,
      matched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY(link_id, project_id),
      UNIQUE(link_id, book_id)
    );
    CREATE TABLE IF NOT EXISTS erolate_ad_log (
      link_id INTEGER NOT NULL,
      project_id INTEGER NOT NULL,
      rulate_chapter_id INTEGER NOT NULL,
      erolate_book_id INTEGER NOT NULL,
      html_hash TEXT NOT NULL,
      status TEXT NOT NULL CHECK(status IN ('done','review','failed')),
      action TEXT NOT NULL DEFAULT '',
      last_error TEXT NOT NULL DEFAULT '',
      advertised_book_ids TEXT NOT NULL DEFAULT '[]',
      updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY(link_id, project_id, rulate_chapter_id)
    );
    CREATE TABLE IF NOT EXISTS sidecar_imports (
      name TEXT PRIMARY KEY,
      imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );";

fn ordinary(path: &Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(meta)
            if meta.is_file() && !meta.file_type().is_symlink() && path.canonicalize()? == path =>
        {
            Ok(true)
        }
        Ok(_) => Err("redirected Erolate ledger file".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

fn path(root: &Path) -> Result<(PathBuf, bool)> {
    let path = root.join("erolate.sqlite3");
    let present = ordinary(&path)?;
    for suffix in ["-wal", "-shm", "-journal"] {
        let side = root.join(format!("erolate.sqlite3{suffix}"));
        if ordinary(&side)? && !present {
            return Err("orphaned Erolate SQLite sidecar; recovery required".into());
        }
    }
    Ok((path, present))
}

pub(super) fn read(root: &Path) -> Result<Option<Connection>> {
    let (path, present) = path(root)?;
    if present {
        Ok(Some(crate::open_read_only(&path)?))
    } else {
        Ok(None)
    }
}

fn columns(conn: &Connection, table: &str) -> Result<BTreeSet<String>> {
    // All callers use fixed table names from this module, never user input.
    let mut statement = conn.prepare(&format!("PRAGMA table_info({table})"))?;
    let rows = statement.query_map([], |row| row.get::<_, String>(1))?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

fn imported(conn: &Connection) -> Result<bool> {
    if columns(conn, "sidecar_imports")?.is_empty() {
        return Ok(false);
    }
    Ok(conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM sidecar_imports WHERE name=?)",
        [MARKER],
        |row| row.get(0),
    )?)
}

pub(super) fn ready(conn: &Connection) -> Result<bool> {
    if !imported(conn)? {
        return Ok(false);
    }
    for (table, required) in TABLES {
        let actual = columns(conn, table)?;
        if !required.iter().all(|column| actual.contains(*column)) {
            return Ok(false);
        }
    }
    Ok(true)
}

fn count(conn: &Connection, table: &str) -> Result<i64> {
    if columns(conn, table)?.is_empty() {
        return Ok(0);
    }
    Ok(
        conn.query_row(&format!("SELECT COUNT(*) FROM {table}"), [], |row| {
            row.get(0)
        })?,
    )
}

pub(super) fn has_legacy(conn: &Connection) -> Result<bool> {
    for (table, _) in TABLES {
        if count(conn, table)? != 0 {
            return Ok(true);
        }
    }
    Ok(false)
}

fn copy_table(
    target: &Connection,
    legacy: &Connection,
    table: &str,
    required: &[&str],
) -> Result<()> {
    let old = columns(legacy, table)?;
    if old.is_empty() {
        return Ok(());
    }
    let names: Vec<_> = required
        .iter()
        .copied()
        .filter(|name| old.contains(*name))
        .collect();
    if required
        .iter()
        .any(|name| !old.contains(*name) && !matches!(*name, "excluded" | "advertised_book_ids"))
    {
        return Err("legacy Erolate schema needs explicit review".into());
    }
    let fields = names.join(",");
    let marks = vec!["?"; names.len()].join(",");
    let mut select = legacy.prepare(&format!("SELECT {fields} FROM {table}"))?;
    let mut rows = select.query([])?;
    let mut insert = target.prepare(&format!("INSERT INTO {table}({fields}) VALUES({marks})"))?;
    while let Some(row) = rows.next()? {
        let values = (0..names.len())
            .map(|index| row.get::<_, Value>(index))
            .collect::<rusqlite::Result<Vec<_>>>()?;
        insert.execute(params_from_iter(values))?;
    }
    Ok(())
}

pub(super) fn writable(root: &Path, create: bool) -> Result<Connection> {
    let (path, present) = path(root)?;
    if !present {
        if !create {
            return Err("initialize Erolate ledger first".into());
        }
        OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)?;
    }
    let conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    conn.busy_timeout(Duration::from_secs(5))?;
    conn.pragma_update(None, "foreign_keys", true)?;
    conn.pragma_update(None, "synchronous", "FULL")?;
    if create {
        conn.pragma_update(None, "journal_mode", "WAL")?;
    }
    Ok(conn)
}

fn backup_legacy_ledger(root: &Path) -> Result<()> {
    if crate::workspace_profile::is_live(root)? {
        if let Some(conn) = read(root)? {
            let needs_backup = !ready(&conn)?;
            drop(conn);
            if needs_backup {
                crate::snapshot::backup_before_schema_change(&root.join("erolate.sqlite3"))?;
            }
        }
    }
    Ok(())
}

fn ensure_columns(conn: &Connection) -> Result<()> {
    for (table, column, ddl) in [
        ("erolate_books", "excluded", "INTEGER NOT NULL DEFAULT 0"),
        (
            "erolate_ad_log",
            "advertised_book_ids",
            "TEXT NOT NULL DEFAULT '[]'",
        ),
    ] {
        if !columns(conn, table)?.contains(column) {
            conn.execute_batch(&format!("ALTER TABLE {table} ADD COLUMN {column} {ddl}"))?;
        }
    }
    Ok(())
}

pub(super) fn initialize(root: &Path, legacy: &Connection) -> Result<()> {
    backup_legacy_ledger(root)?;
    let mut conn = writable(root, true)?;
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(DDL)?;
    ensure_columns(&tx)?;
    if !imported(&tx)? {
        if has_legacy(legacy)? {
            // Without the historical import receipt, never guess which
            // of two populated ledgers is authoritative.
            if has_legacy(&tx)? {
                return Err("both Erolate ledgers contain data without migration receipt".into());
            }
            for (table, fields) in TABLES {
                copy_table(&tx, legacy, table, fields)?;
            }
        }
        tx.execute("INSERT INTO sidecar_imports(name) VALUES(?)", [MARKER])?;
    }
    if !ready(&tx)? {
        return Err("incomplete Erolate ledger schema".into());
    }
    tx.commit()?;
    Ok(())
}
