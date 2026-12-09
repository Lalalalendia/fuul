//! Original SQLite recovery snapshot envelope. The caller supplies the
//! original EPUB identity; signature computation belongs at the file boundary.
use super::{
    identity::{epub_signature, separate_target},
    schema,
    state::Queue,
};
use crate::{settings_io, snapshot::copy_pages, Result};
use rusqlite::{params, Connection, OpenFlags};
use std::{
    fs::{self, OpenOptions},
    path::Path,
};

fn identity(signature: &str) -> Result<()> {
    if signature.len() != 32 || !signature.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("invalid EPUB signature".into());
    }
    Ok(())
}

fn check(conn: &Connection) -> Result<()> {
    let result: String = conn.query_row("PRAGMA quick_check", [], |row| row.get(0))?;
    if result != "ok" {
        return Err("queue snapshot integrity check failed".into());
    }
    Ok(())
}

fn validate(conn: &Connection, signature: &str) -> Result<()> {
    check(conn)?;
    let count: i64 = conn.query_row(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table'
         AND name IN ('tasks','task_errors','chunk_results','glossary_results','meta_info')",
        [],
        |row| row.get(0),
    )?;
    if count != 5 {
        return Err("missing required queue snapshot tables".into());
    }
    let saved: String = conn.query_row(
        "SELECT value FROM meta_info WHERE key='epub_sig'",
        [],
        |row| row.get(0),
    )?;
    if saved != signature {
        return Err("queue snapshot belongs to another EPUB".into());
    }
    Ok(())
}

impl Queue {
    /// Caller must compute the Python-compatible EPUB signature from the
    /// actual source file. Do not pass an unverified value from the snapshot.
    pub fn save_snapshot(&self, path: &Path, epub: &str, signature: &str) -> Result<()> {
        self.save_revision(path, epub, signature).map(|_| ())
    }

    pub fn save_for_epub(&self, path: &Path, epub: &Path) -> Result<()> {
        separate_target(path, epub)?;
        self.save_snapshot(
            path,
            epub.to_str().ok_or("non-Unicode EPUB path")?,
            &epub_signature(epub)?,
        )
    }

    pub fn restore_for_epub(path: &Path, epub: &Path, now: f64) -> Result<Self> {
        Self::restore_snapshot(path, &epub_signature(epub)?, now)
    }

    pub(crate) fn save_revision(&self, path: &Path, epub: &str, signature: &str) -> Result<u64> {
        identity(signature)?;
        if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
            fs::create_dir_all(parent)?;
        }
        self.read(|source| {
            let (temp, file) = settings_io::temp(path)?;
            drop(file);
            let mut target =
                Connection::open_with_flags(&temp.0, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
            copy_pages(source, &mut target)?;
            target.execute_batch(
                "CREATE TABLE IF NOT EXISTS meta_info (key TEXT PRIMARY KEY,value TEXT)",
            )?;
            target.execute(
                "INSERT OR REPLACE INTO meta_info VALUES ('epub_sig',?),('epub_path',?)",
                params![signature, epub],
            )?;
            check(&target)?;
            drop(target);
            // FlushFileBuffers on Windows requires a writable handle.
            OpenOptions::new().write(true).open(&temp.0)?.sync_all()?;
            settings_io::replace(&temp.0, path)?;
            Ok(self.revision())
        })
    }

    /// Restore into a new staging queue, never into the current live database.
    /// Completed and failed tasks stay terminal; only active work is rescued.
    pub fn restore_snapshot(path: &Path, signature: &str, now: f64) -> Result<Self> {
        identity(signature)?;
        if !now.is_finite() {
            return Err("invalid recovery timestamp".into());
        }
        let source = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
        validate(&source, signature)?;
        let mut staging = Connection::open_in_memory()?;
        copy_pages(&source, &mut staging)?;
        schema::initialize(&mut staging)?;
        check(&staging)?;
        let tx = staging.transaction()?;
        tx.execute_batch(
            "UPDATE tasks SET status='pending',worker_id=NULL,
             priority=CASE WHEN priority<1 THEN 1 ELSE priority END WHERE status='in_progress'",
        )?;
        tx.execute(
            "UPDATE translation_debts SET status='pending',worker_id=NULL,updated_at=?
             WHERE status='in_progress'",
            [now],
        )?;
        tx.commit()?;
        Ok(Self::from_connection(staging))
    }
}
