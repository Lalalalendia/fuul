//! SQLite-owned WAL settlement at a proven joined cooperative session boundary.
use crate::snapshot::{no_sidecars, quick_check, sha256_file, verify_closed_database};
use crate::Result;
use rusqlite::{Connection, OpenFlags};
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::time::Duration;

fn sidecar(path: &Path, suffix: &str) -> PathBuf {
    let mut name = path.as_os_str().to_os_string();
    name.push(suffix);
    PathBuf::from(name)
}

fn size(path: &Path) -> Result<Option<u64>> {
    let meta = match fs::symlink_metadata(path) {
        Ok(meta) => meta,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error.into()),
    };
    if !meta.is_file() || meta.file_type().is_symlink() || path.canonicalize()? != path {
        return Err("HOLD: nonordinary SQLite session sidecar".into());
    }
    Ok(Some(meta.len()))
}

fn checkpoint(path: &Path) -> Result<()> {
    let conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    conn.busy_timeout(Duration::from_secs(2))?;
    conn.pragma_update(None, "query_only", true)?;
    let mode: String = conn.query_row("PRAGMA journal_mode", [], |row| row.get(0))?;
    if !mode.eq_ignore_ascii_case("wal") {
        return Err("HOLD: session sidecars require a WAL-mode database".into());
    }
    quick_check(&conn)?;
    let status: (i64, i64, i64) = conn.query_row("PRAGMA wal_checkpoint(TRUNCATE)", [], |row| {
        Ok((row.get(0)?, row.get(1)?, row.get(2)?))
    })?;
    if status != (0, 0, 0) {
        return Err(format!("HOLD: incomplete session WAL checkpoint: {status:?}").into());
    }
    quick_check(&conn)?;
    conn.close().map_err(|(_, error)| error)?;
    no_sidecars(path)
}

/// Caller must own the entire cooperative profile, have joined every reader
/// and writer from a successful session, and hold the installation guard.
/// Never use for initial admission, an interrupted session or an unknown DB.
/// SQLite checkpoints committed WAL frames; this code never unlinks journals.
pub fn settle_closed_session(path: &Path) -> Result<()> {
    if size(&sidecar(path, "-journal"))?.is_some() {
        return Err("HOLD: rollback journal at joined session boundary".into());
    }
    let wal = size(&sidecar(path, "-wal"))?;
    let shm = size(&sidecar(path, "-shm"))?;
    let Some(wal) = wal else {
        if shm.is_some() {
            return Err("HOLD: SHM without WAL at joined session boundary".into());
        }
        return verify_closed_database(path);
    };
    if wal != 0 && wal < 32 {
        return Err("HOLD: incomplete WAL header at joined session boundary".into());
    }
    let before = if wal == 0 {
        Some(sha256_file(path)?)
    } else {
        None
    };
    checkpoint(path)?;
    if let Some(before) = before {
        if sha256_file(path)? != before {
            return Err("HOLD: empty-WAL settlement changed database bytes".into());
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    struct Scratch(PathBuf);
    impl Scratch {
        fn new() -> Self {
            let nonce = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let root = std::env::temp_dir()
                .join(format!("fuul-session-wal-{}-{nonce}", std::process::id()));
            fs::create_dir(&root).unwrap();
            Self(root.canonicalize().unwrap())
        }
        fn database(&self) -> PathBuf {
            let path = self.0.join("projects.sqlite3");
            let conn = Connection::open(&path).unwrap();
            conn.execute_batch(
                "PRAGMA journal_mode=WAL; CREATE TABLE items(value INTEGER);
                 INSERT INTO items VALUES(1);",
            )
            .unwrap();
            conn.close().unwrap();
            path
        }
    }
    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn reader(path: &Path) -> Connection {
        let conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY).unwrap();
        assert_eq!(
            conn.query_row("SELECT COUNT(*) FROM items", [], |row| row.get::<_, i64>(0))
                .unwrap(),
            1
        );
        conn
    }

    #[test]
    fn empty_reader_wal_keeps_database_bytes() {
        let root = Scratch::new();
        let db = root.database();
        let before = sha256_file(&db).unwrap();
        reader(&db).close().unwrap();
        assert_eq!(size(&sidecar(&db, "-wal")).unwrap(), Some(0));
        assert!(verify_closed_database(&db).is_err());
        settle_closed_session(&db).unwrap();
        verify_closed_database(&db).unwrap();
        assert_eq!(sha256_file(&db).unwrap(), before);
    }

    #[test]
    fn committed_frames_survive_last_reader_and_busy_refusal() {
        let root = Scratch::new();
        let db = root.database();
        let reading = reader(&db);
        reading
            .execute_batch("BEGIN; SELECT * FROM items;")
            .unwrap();
        let writer = Connection::open(&db).unwrap();
        writer
            .execute_batch("PRAGMA wal_autocheckpoint=0; INSERT INTO items VALUES(2);")
            .unwrap();
        writer.close().unwrap();
        assert!(size(&sidecar(&db, "-wal")).unwrap().unwrap() > 32);
        assert!(settle_closed_session(&db).is_err());
        reading.execute_batch("COMMIT").unwrap();
        reading.close().unwrap();
        settle_closed_session(&db).unwrap();
        verify_closed_database(&db).unwrap();
        let conn = Connection::open(&db).unwrap();
        assert_eq!(
            conn.query_row("SELECT SUM(value) FROM items", [], |row| row
                .get::<_, i64>(0))
                .unwrap(),
            3
        );
        conn.close().unwrap();
        no_sidecars(&db).unwrap();
    }

    #[test]
    fn never_remove_unknown_or_rollback_journal() {
        let root = Scratch::new();
        let db = root.database();
        let journal = sidecar(&db, "-journal");
        let before = sha256_file(&db).unwrap();
        fs::write(&journal, b"unresolved fixture").unwrap();
        assert!(settle_closed_session(&db).is_err());
        assert_eq!(fs::read(journal).unwrap(), b"unresolved fixture");
        assert_eq!(sha256_file(&db).unwrap(), before);
    }
}
