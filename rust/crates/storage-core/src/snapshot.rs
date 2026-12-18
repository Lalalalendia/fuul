//! Isolated, unpublished SQLite snapshot set.
//! Existing live DBs and archives are never replaced or pruned.
use crate::Result;
use rusqlite::{
    backup::{Backup, StepResult},
    Connection, OpenFlags,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs::{self, File, OpenOptions},
    io::Read,
    path::{Path, PathBuf},
    thread,
    time::{Duration, Instant},
};

const FIXED: &[&str] = &[
    "projects.sqlite3",
    "erolate.sqlite3",
    "connected_network.sqlite3",
    "diagnostics.sqlite3",
    "source_parser/china_projects.db",
    "gemini/rpd_ledger.sqlite3",
];

const PAGE_BATCH: i32 = 2048;
const RETRY_DELAY: Duration = Duration::from_millis(20);
const STEP_BUDGET: Duration = Duration::from_secs(30);

fn safe_relative(root: &Path, path: &Path) -> Result<String> {
    let relative = path
        .strip_prefix(root)
        .map_err(|_| "database resolves outside data directory")?;
    let parts = relative
        .components()
        .map(|part| {
            if let std::path::Component::Normal(name) = part {
                let text = name.to_str().ok_or("non-UTF-8 database path")?;
                if text.contains('\\') || text.contains(':') {
                    return Err("unsupported database path component");
                }
                Ok(text)
            } else {
                Err("invalid database path component")
            }
        })
        .collect::<std::result::Result<Vec<_>, _>>()?;
    if parts.is_empty() {
        return Err("empty database path".into());
    }
    Ok(parts.join("/"))
}

/// The original Python manager owns this explicit allowlist. Do not glob
/// arbitrary .sqlite files (browser profiles and session queues are excluded).
pub fn discover_databases(data_dir: &Path) -> Result<Vec<(String, PathBuf)>> {
    if !data_dir.exists() {
        return Ok(Vec::new());
    }
    let root = data_dir.canonicalize()?;
    if !root.is_dir() {
        return Err("data directory is not a directory".into());
    }
    let mut candidates: Vec<PathBuf> = FIXED.iter().map(|rel| root.join(rel)).collect();
    let projects = root.join("gemini/projects");
    if projects.is_dir() {
        let mut extra = Vec::new();
        for entry in fs::read_dir(projects)? {
            let entry = entry?;
            if entry.file_name().to_string_lossy().starts_with("project_") {
                extra.push(entry.path().join("translation_quality.sqlite"));
            }
        }
        extra.sort();
        candidates.extend(extra);
    }
    let mut seen = BTreeMap::new();
    for path in candidates {
        if !path.is_file() {
            continue;
        }
        let resolved = path.canonicalize()?;
        let rel = safe_relative(&root, &resolved)?;
        let key = if cfg!(windows) {
            rel.to_lowercase()
        } else {
            rel.clone()
        };
        seen.entry(key).or_insert((rel, resolved));
    }
    let mut out: Vec<_> = seen.into_values().collect();
    out.sort_by(|a, b| a.0.cmp(&b.0));
    Ok(out)
}

pub(crate) fn quick_check(conn: &Connection) -> Result<()> {
    let mut stmt = conn.prepare("PRAGMA quick_check")?;
    let checks = stmt
        .query_map([], |row| row.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    if checks.len() != 1 || !checks[0].eq_ignore_ascii_case("ok") {
        return Err("SQLite snapshot quick_check failed".into());
    }
    Ok(())
}

pub(crate) fn sha256_file(path: &Path) -> Result<String> {
    let mut source = File::open(path)?;
    let mut buffer = vec![0; 1024 * 1024];
    let mut digest = Sha256::new();
    loop {
        let count = source.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        digest.update(&buffer[..count]);
    }
    Ok(format!("{:x}", digest.finalize()))
}

pub(crate) fn copy_pages(src: &Connection, dst: &mut Connection) -> Result<()> {
    let backup = Backup::new(src, dst)?;
    let start = Instant::now();
    loop {
        if start.elapsed() >= STEP_BUDGET {
            return Err("SQLite snapshot step budget exhausted".into());
        }
        match backup.step(PAGE_BATCH)? {
            StepResult::Done => break,
            StepResult::More | StepResult::Busy | StepResult::Locked => thread::sleep(RETRY_DELAY),
            _ => return Err("unknown SQLite backup step result".into()),
        }
    }
    Ok(())
}

pub(crate) fn snapshot_one(source: &Path, target: &Path) -> Result<()> {
    let src = Connection::open_with_flags(source, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    snapshot_connection(src, target)
}

// A closed WAL-mode source needs a query-only read-write connection so
// SQLite removes its own transient WAL/SHM on last close. This is safe only
// when the caller owns the entire offline profile, not for online backups.
fn snapshot_closed_one(source: &Path, target: &Path) -> Result<()> {
    no_sidecars(source)?;
    let before = sha256_file(source)?;
    let src = Connection::open_with_flags(source, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    let result = snapshot_connection(src, target);
    no_sidecars(source)?;
    if sha256_file(source)? != before {
        return Err("HOLD: offline snapshot changed source database bytes".into());
    }
    result
}

/// Recover and normalize a database in an unpublished private import copy.
/// The caller has already verified the raw database and journal bytes.
/// Never pass an original user database: SQLite may recover or checkpoint it.
pub fn snapshot_imported_database(private_copy: &Path, target: &Path) -> Result<()> {
    let src = Connection::open_with_flags(private_copy, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    snapshot_connection(src, target)
}

fn snapshot_connection(src: Connection, target: &Path) -> Result<()> {
    src.busy_timeout(Duration::from_secs(2))?;
    src.pragma_update(None, "query_only", true)?;
    // Reserve the new filename before SQLite opens it; never replace a file.
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(target)?;
    let mut dst = Connection::open_with_flags(target, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    dst.busy_timeout(Duration::from_secs(2))?;
    copy_pages(&src, &mut dst)?;
    // A standalone DB must not depend on any destination WAL sidecar.
    // The logical content is the contract, not SQLite header byte identity.
    let journal: String = dst.query_row("PRAGMA journal_mode=DELETE", [], |row| row.get(0))?;
    if !journal.eq_ignore_ascii_case("delete") {
        return Err("could not produce standalone snapshot".into());
    }
    quick_check(&dst)?;
    dst.close().map_err(|(_, e)| e)?;
    src.close().map_err(|(_, e)| e)?;
    for suffix in ["-wal", "-shm", "-journal"] {
        let mut sidecar = target.as_os_str().to_os_string();
        sidecar.push(suffix);
        if PathBuf::from(sidecar).exists() {
            return Err("snapshot unexpectedly depends on a sidecar".into());
        }
    }
    OpenOptions::new().write(true).open(target)?.sync_all()?;
    Ok(())
}

/// Only fresh private staging directories outside the source tree are allowed.
/// Ordinary errors remove the stage; process-kill cleanup and durable ZIP
/// publication are separate work. The caller must not consume incomplete stages.
pub fn stage_databases(data_dir: &Path, stage: &Path) -> Result<Value> {
    stage_with(data_dir, stage, snapshot_one)
}

pub(crate) fn stage_closed_databases(data_dir: &Path, stage: &Path) -> Result<Value> {
    stage_with(data_dir, stage, snapshot_closed_one)
}

fn stage_with(
    data_dir: &Path,
    stage: &Path,
    snapshot: impl Fn(&Path, &Path) -> Result<()>,
) -> Result<Value> {
    let databases = discover_databases(data_dir)?;
    if stage.exists() {
        return Err("snapshot stage already exists".into());
    }
    if databases.is_empty() {
        return Ok(json!({"database_count":0,"total_bytes":0,"databases":[]}));
    }
    let data_root = data_dir.canonicalize()?;
    let parent = stage.parent().ok_or("stage needs an existing parent")?;
    let stage_parent = parent.canonicalize()?;
    if stage_parent.starts_with(&data_root) {
        return Err("snapshot stage must be outside source data directory".into());
    }
    let name = stage.file_name().ok_or("invalid stage filename")?;
    let stage = stage_parent.join(name);
    fs::create_dir(&stage)?;
    let result = (|| -> Result<Value> {
        let mut entries = Vec::new();
        let mut total = 0u64;
        for (rel, source) in databases {
            let target = stage.join("files").join(&rel);
            fs::create_dir_all(target.parent().ok_or("invalid snapshot target")?)?;
            snapshot(&source, &target)?;
            let size = fs::metadata(&target)?.len();
            total = total.checked_add(size).ok_or("snapshot size overflow")?;
            entries.push(
                json!({"path":rel,"size":size,"quick_check":"ok","sha256":sha256_file(&target)?}),
            );
        }
        Ok(json!({"database_count":entries.len(),"total_bytes":total,"databases":entries}))
    })();
    if result.is_err() {
        // Never attempt cleanup of a pre-existing directory. Failure to clean
        // is reported and the stage remains unpublished.
        if let Err(cleanup) = fs::remove_dir_all(&stage) {
            return Err(format!("snapshot failed; stage cleanup also failed: {cleanup}").into());
        }
    }
    result
}

// The known legacy paths are at most four directories below the data root.
fn live_schema_root(database: &Path) -> Result<Option<PathBuf>> {
    let path = database.canonicalize()?;
    for root in path.ancestors().skip(1).take(6) {
        if crate::workspace_profile::is_live(root)? {
            return Ok(Some(root.to_owned()));
        }
    }
    Ok(None)
}

/// Preserve only the affected existing DB before an actual schema change.
/// The result is a standalone verified SQLite file in the user's own
/// backup directory, not a second profile or a copy of the book library.
pub(crate) fn backup_before_schema_change(database: &Path) -> Result<()> {
    let Some(root) = live_schema_root(database)? else {
        return Ok(());
    };
    backup_before_schema_change_at(&root, database)
}

/// Explicit root for the first legacy schema migration, before admission.
/// Caller holds the native profile owner and writer leases.
pub(crate) fn backup_before_schema_change_at(root: &Path, database: &Path) -> Result<()> {
    let database = database.canonicalize()?;
    if root.canonicalize()? != root || !database.starts_with(root) {
        return Err("schema backup must stay inside the selected profile".into());
    }
    let dir = root.join("db_backups");
    if !dir.exists() {
        fs::create_dir(&dir)?;
    }
    if !dir.is_dir() || dir.canonicalize()? != dir {
        return Err("ordinary schema backup directory required".into());
    }
    if dir.join("restore_pending.json").exists() {
        return Err("pending restore prevents schema migration".into());
    }
    let file = database
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or("invalid database filename")?;
    let nonce = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)?
        .as_nanos();
    let name = format!("db_schema_{file}_{}_{nonce}", std::process::id());
    let partial = dir.join(format!(".{name}.partial"));
    let target = dir.join(format!("{name}.sqlite3"));
    let result = snapshot_one(&database, &partial)
        .and_then(|_| verify_closed_database(&partial))
        .and_then(|_| fs::hard_link(&partial, &target).map_err(Into::into));
    if partial.is_file() {
        fs::remove_file(&partial)?;
    }
    result
}

/// These are compile-time CREATE TABLE/INDEX IF NOT EXISTS statements,
/// never arbitrary SQL supplied by a user. A complete schema needs no backup.
pub(crate) fn backup_for_missing_ddl(
    database: &Path,
    conn: &Connection,
    ddl: &[&str],
) -> Result<()> {
    if live_schema_root(database)?.is_none() {
        return Ok(());
    }
    for statement in ddl.iter().flat_map(|sql| sql.split(';')) {
        let words: Vec<_> = statement.split_whitespace().collect();
        if words.is_empty() {
            continue;
        }
        let [create, kind, if_word, not, exists, name, ..] = words.as_slice() else {
            return Err("unexpected static schema statement".into());
        };
        if (*create, *if_word, *not, *exists) != ("CREATE", "IF", "NOT", "EXISTS")
            || !matches!(*kind, "TABLE" | "INDEX")
        {
            return Err("unexpected static schema statement".into());
        }
        let name = name.split('(').next().ok_or("missing static schema name")?;
        let present: bool = conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type=lower(?1) AND name=?2)",
            [*kind, name],
            |row| row.get(0),
        )?;
        if !present {
            return backup_before_schema_change(database);
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn live_schema_backup_only_when_an_object_is_missing() {
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root =
            std::env::temp_dir().join(format!("fuul-live-schema-{}-{nonce}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let root = root.canonicalize().unwrap();
        let path = root.join("projects.sqlite3");
        let conn = Connection::open(&path).unwrap();
        conn.execute_batch("CREATE TABLE sample(value INTEGER); INSERT INTO sample VALUES(42);")
            .unwrap();
        let owner = crate::workspace_profile::owner_lock(&root).unwrap();
        let writer = crate::workspace_profile::live_writer_lock(&root).unwrap();
        crate::workspace_profile::admit(&root).unwrap();
        backup_for_missing_ddl(
            &path,
            &conn,
            &["CREATE TABLE IF NOT EXISTS sample(value INTEGER);"],
        )
        .unwrap();
        assert!(!root.join("db_backups").exists());
        backup_for_missing_ddl(
            &path,
            &conn,
            &["CREATE INDEX IF NOT EXISTS sample_idx ON sample(value);"],
        )
        .unwrap();
        let backups: Vec<_> = fs::read_dir(root.join("db_backups"))
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .collect();
        assert_eq!(backups.len(), 1);
        let saved = Connection::open(&backups[0]).unwrap();
        let value: i64 = saved
            .query_row("SELECT value FROM sample", [], |row| row.get(0))
            .unwrap();
        assert_eq!(value, 42);
        drop(saved);
        conn.execute_batch("CREATE INDEX IF NOT EXISTS sample_idx ON sample(value);")
            .unwrap();
        backup_for_missing_ddl(
            &path,
            &conn,
            &["CREATE INDEX IF NOT EXISTS sample_idx ON sample(value);"],
        )
        .unwrap();
        assert_eq!(fs::read_dir(root.join("db_backups")).unwrap().count(), 1);
        drop(conn);
        drop(writer);
        drop(owner);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn path_escape_is_rejected() {
        assert!(safe_relative(Path::new("/data"), Path::new("/other/a")).is_err());
    }
    #[test]
    fn fixed_allowlist_excludes_transient_queue_and_browser_profile() {
        assert_eq!(FIXED.len(), 6);
        assert!(FIXED
            .iter()
            .all(|rel| !rel.contains("queue_snapshot") && !rel.contains("browser")));
    }
}

pub(crate) fn no_sidecars(path: &Path) -> Result<()> {
    for suffix in ["-wal", "-shm", "-journal"] {
        let mut name = path.as_os_str().to_os_string();
        name.push(suffix);
        match fs::symlink_metadata(PathBuf::from(name)) {
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
            Ok(_) => {
                return Err(format!(
                    "HOLD: SQLite sidecar present ({suffix}); close/checkpoint profile"
                )
                .into())
            }
        }
    }
    Ok(())
}

/// Let SQLite recover its own journals in an explicitly selected user DB.
/// This performs no DDL or data mutation. The application must be closed;
/// BEGIN IMMEDIATE catches an already-active database writer, not a future
/// noncooperating Python process.
pub fn verify_live_database(path: &Path, deep: bool) -> Result<()> {
    let conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    conn.busy_timeout(Duration::from_secs(2))?;
    conn.execute_batch("BEGIN IMMEDIATE")?;
    if deep {
        quick_check(&conn)?;
    }
    conn.execute_batch("ROLLBACK")?;
    conn.close().map_err(|(_, error)| error)?;
    Ok(())
}

/// Validate a standalone, explicitly selected offline SQLite file. The
/// caller must own the profile and close every writer first. This rejects
/// even an empty sidecar; it is not an acquisition of a writer lease.
pub fn verify_closed_database(path: &Path) -> Result<()> {
    no_sidecars(path)?;
    // A read-only connection to a closed WAL-mode DB can leave new empty
    // WAL/SHM sidecars. Under the exclusive offline ownership contract,
    // a read-write handle with query_only closes and cleans them normally.
    // No schema or row update is permitted.
    let before = sha256_file(path)?;
    let conn = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    conn.pragma_update(None, "query_only", true)?;
    quick_check(&conn)?;
    conn.close().map_err(|(_, error)| error)?;
    no_sidecars(path)?;
    if sha256_file(path)? != before {
        return Err("HOLD: offline verification changed database bytes".into());
    }
    Ok(())
}
