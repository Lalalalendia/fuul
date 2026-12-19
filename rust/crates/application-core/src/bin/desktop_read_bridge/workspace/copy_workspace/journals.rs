//! Journal recovery is restricted to the verified unpublished import copy.
//! Original profile files are never opened by SQLite or removed.
use crate::workspace::paths::ordinary;
use fuul_storage_core::{snapshot, Result};
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File};
use std::io::{ErrorKind, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

const SUFFIXES: [&str; 3] = ["-wal", "-shm", "-journal"];
const ROLLBACK_MAGIC: [u8; 8] = [0xd9, 0xd5, 0x05, 0xf9, 0x20, 0xa1, 0x63, 0xd7];

fn suffix(path: &Path) -> Option<&'static str> {
    let name = path.file_name()?.to_string_lossy().to_ascii_lowercase();
    SUFFIXES.into_iter().find(|suffix| name.ends_with(suffix))
}

pub(super) fn is_sidecar(path: &Path) -> bool {
    suffix(path).is_some()
}

pub(super) fn group(plan: &BTreeMap<PathBuf, u64>) -> Result<BTreeSet<PathBuf>> {
    let mut databases = BTreeSet::new();
    for relative in plan.keys() {
        let Some(suffix) = suffix(relative) else {
            continue;
        };
        let name = relative
            .file_name()
            .and_then(|name| name.to_str())
            .ok_or("Unsupported SQLite journal filename")?;
        let base = name
            .strip_suffix(suffix)
            .filter(|name| !name.is_empty())
            .ok_or("Unsupported SQLite journal filename")?;
        let database = relative.with_file_name(base);
        if is_sidecar(&database) || !plan.contains_key(&database) {
            return Err(format!(
                "SQLite journal without its database: {}",
                relative.display()
            )
            .into());
        }
        databases.insert(database);
    }
    Ok(databases)
}

fn adjacent(database: &Path, suffix: &str) -> PathBuf {
    let mut name = database.as_os_str().to_os_string();
    name.push(suffix);
    PathBuf::from(name)
}

fn optional_file(path: &Path) -> Result<Option<File>> {
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
        Ok(_) => {
            if !ordinary(path)?.is_file() {
                return Err("Nonordinary SQLite journal".into());
            }
            Ok(Some(File::open(path)?))
        }
    }
}

fn database_header(database: &Path) -> Result<[u8; 100]> {
    let mut header = [0; 100];
    File::open(database)?.read_exact(&mut header)?;
    if &header[..16] != b"SQLite format 3\0" {
        return Err("Invalid SQLite database header".into());
    }
    Ok(header)
}

fn be(bytes: &[u8]) -> u32 {
    u32::from_be_bytes(bytes.try_into().expect("four-byte SQLite field"))
}

fn word(bytes: &[u8], big: bool) -> u32 {
    let bytes = bytes.try_into().expect("four-byte SQLite checksum word");
    if big {
        u32::from_be_bytes(bytes)
    } else {
        u32::from_le_bytes(bytes)
    }
}

// SQLite's documented rolling WAL checksum; SQLite still decides which
// complete transactions are committed. Reject damaged full current frames
// rather than silently accepting a truncated logical database.
fn checksum(bytes: &[u8], big: bool, state: &mut [u32; 2]) {
    for pair in bytes.chunks_exact(8) {
        state[0] = state[0]
            .wrapping_add(word(&pair[..4], big))
            .wrapping_add(state[1]);
        state[1] = state[1]
            .wrapping_add(word(&pair[4..], big))
            .wrapping_add(state[0]);
    }
}

fn valid_checksum(bytes: &[u8], state: [u32; 2]) -> bool {
    be(&bytes[..4]) == state[0] && be(&bytes[4..8]) == state[1]
}

fn validate_frames(
    file: &mut File,
    remaining: u64,
    header: &[u8; 32],
    page_size: usize,
    big: bool,
    mut state: [u32; 2],
) -> Result<()> {
    let frame_size = 24 + page_size as u64;
    let mut frame = [0; 24];
    let mut page = vec![0; page_size];
    for _ in 0..remaining / frame_size {
        file.read_exact(&mut frame)?;
        file.read_exact(&mut page)?;
        // SQLite reuses WAL files; a different salt marks old frames.
        if frame[8..16] != header[16..24] {
            break;
        }
        checksum(&frame[..8], big, &mut state);
        checksum(&page, big, &mut state);
        if be(&frame[..4]) == 0 || !valid_checksum(&frame[16..24], state) {
            return Err("Damaged SQLite WAL frame".into());
        }
    }
    // An incomplete trailing frame is not a committed SQLite transaction.
    Ok(())
}

fn validate_wal(database: &Path, db: &[u8; 100]) -> Result<bool> {
    let Some(mut file) = optional_file(&adjacent(database, "-wal"))? else {
        return Ok(false);
    };
    let len = file.metadata()?.len();
    if len == 0 {
        return Ok(false);
    }
    let mut header = [0; 32];
    file.read_exact(&mut header)?;
    let magic = be(&header[..4]);
    let page_size = be(&header[8..12]);
    let db_size = match u16::from_be_bytes([db[16], db[17]]) {
        1 => 65536,
        size => u32::from(size),
    };
    if !matches!(magic, 0x377f0682 | 0x377f0683)
        || be(&header[4..8]) != 3007000
        || page_size != db_size
        || !(512..=65536).contains(&page_size)
        || !page_size.is_power_of_two()
        || db[18..20] != [2, 2]
    {
        return Err("Invalid SQLite WAL header or database mode".into());
    }
    let big = magic == 0x377f0683;
    let mut state = [0; 2];
    checksum(&header[..24], big, &mut state);
    if !valid_checksum(&header[24..32], state) {
        return Err("Damaged SQLite WAL header checksum".into());
    }
    validate_frames(&mut file, len - 32, &header, page_size as usize, big, state)?;
    Ok(true)
}

fn validate_rollback(database: &Path) -> Result<bool> {
    let Some(mut file) = optional_file(&adjacent(database, "-journal"))? else {
        return Ok(false);
    };
    let len = file.metadata()?.len();
    if len == 0 {
        return Ok(false);
    }
    let mut header = [0; 8];
    file.read_exact(&mut header)?;
    // A PERSIST journal with a zeroed header is inactive.
    if header == [0; 8] {
        return Ok(false);
    }
    if header != ROLLBACK_MAGIC || len < 28 {
        return Err("Invalid SQLite rollback journal header".into());
    }
    // A multi-database super-journal can name external original paths.
    // Never allow SQLite to follow such references from a private copy.
    file.seek(SeekFrom::End(-8))?;
    let mut tail = [0; 8];
    file.read_exact(&mut tail)?;
    if tail == ROLLBACK_MAGIC {
        return Err("SQLite multi-database rollback requires explicit recovery".into());
    }
    Ok(true)
}

fn remove_private(path: &Path) -> Result<()> {
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
        Ok(_) => {
            if !ordinary(path)?.is_file() {
                return Err("Nonordinary private SQLite file".into());
            }
            fs::remove_file(path)?;
            Ok(())
        }
    }
}

pub(super) fn preflight(database: &Path) -> Result<()> {
    let header = database_header(database)?;
    let wal = validate_wal(database, &header)?;
    let rollback = validate_rollback(database)?;
    drop(optional_file(&adjacent(database, "-shm"))?);
    if wal && rollback {
        return Err("Conflicting SQLite WAL and active rollback journal".into());
    }
    Ok(())
}

fn normalize(database: &Path, output: &Path) -> Result<()> {
    preflight(database)?;
    // The WAL-index is only a cache of WAL contents. Rebuild it on the
    // private copy; never use shared-memory locks copied from the old process.
    remove_private(&adjacent(database, "-shm"))?;
    snapshot::snapshot_imported_database(database, output)?;
    snapshot::verify_closed_database(output)?;
    // SQLite has closed both handles and the standalone backup is verified.
    // Only the unpublished copy is replaced. Original files remain intact.
    for suffix in SUFFIXES {
        remove_private(&adjacent(database, suffix))?;
    }
    remove_private(database)?;
    fs::rename(output, database)?;
    Ok(())
}

pub(super) fn recover(target: &Path, databases: &BTreeSet<PathBuf>) -> Result<()> {
    if databases.is_empty() {
        return Ok(());
    }
    let stage = target.join(".fuul-import-sqlite-stage");
    fs::create_dir(&stage)?;
    let output = stage.join("database.sqlite3");
    for relative in databases {
        normalize(&target.join(relative), &output)
            .map_err(|error| format!("SQLite import {}: {error}", relative.display()))?;
        println!("Recovered SQLite journal: {}", relative.display());
    }
    fs::remove_dir(stage)?;
    Ok(())
}
