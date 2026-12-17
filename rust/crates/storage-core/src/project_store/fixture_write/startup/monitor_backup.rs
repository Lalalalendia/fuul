//! Rotate only our own verified monitor archives, never ordinary/manual ones.
use crate::{archive, Result};
use std::{
    fs,
    path::{Path, PathBuf},
};

const KEEP: usize = 2;

fn identity(path: &Path) -> Option<(u128, u32)> {
    let name = path.file_name()?.to_str()?;
    let suffix = name.strip_prefix("db_monitor_v1_")?.strip_suffix(".zip")?;
    let (nonce, pid) = suffix.split_once('_')?;
    let parsed = (nonce.parse::<u128>().ok()?, pid.parse::<u32>().ok()?);
    if name != format!("db_monitor_v1_{}_{}.zip", parsed.0, parsed.1)
        || parsed.0 == 0
        || parsed.1 == 0
    {
        return None;
    }
    Some(parsed)
}

fn verified(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|meta| meta.is_file() && !meta.file_type().is_symlink())
        && path.canonicalize().is_ok_and(|actual| actual == path)
        && archive::verify_archive(path)
            .is_ok_and(|manifest| manifest["reason"] == "source_monitor")
}

fn previous(dir: &Path, current: &Path) -> Result<Vec<((u128, u32), PathBuf)>> {
    let mut archives = Vec::new();
    for entry in fs::read_dir(dir)? {
        let path = entry?.path();
        if path != current {
            if let Some(key) = identity(&path) {
                archives.push((key, path));
            }
        }
    }
    archives.sort_by(|a, b| b.0.cmp(&a.0));
    Ok(archives)
}

/// Caller has the writer lease and has just created the current backup.
/// Keep it even if the wall clock moved backwards. Never remove an archive
/// until a second, independently verified monitor backup has been retained.
/// Invalid, redirected, unrecognized and non-monitor files are left untouched.
pub(super) fn rotate(dir: &Path, current: &Path) -> Result<()> {
    if dir.canonicalize()? != dir
        || current.parent() != Some(dir)
        || identity(current).is_none()
        || !verified(current)
    {
        return Err("verified monitor backup required before rotation".into());
    }
    // A restore transaction may pin a backup. Startup checks this too.
    match fs::symlink_metadata(dir.join("restore_pending.json")) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
        Ok(_) => return Err("pending restore prevents monitor backup rotation".into()),
    }
    let mut retained = 1;
    for (_, path) in previous(dir, current)? {
        if !verified(&path) {
            continue;
        }
        if retained < KEEP {
            retained += 1;
            continue;
        }
        fs::remove_file(path)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::Connection;
    use std::time::{SystemTime, UNIX_EPOCH};

    struct Scratch(PathBuf);

    impl Scratch {
        fn new() -> Self {
            let nonce = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let root = std::env::temp_dir().join(format!(
                "fuul-monitor-backups-{}-{nonce}",
                std::process::id()
            ));
            fs::create_dir(&root).unwrap();
            let root = root.canonicalize().unwrap();
            fs::create_dir(root.join("db_backups")).unwrap();
            let db = Connection::open(root.join("projects.sqlite3")).unwrap();
            db.execute_batch("CREATE TABLE sample(value INTEGER); INSERT INTO sample VALUES(42);")
                .unwrap();
            Self(root)
        }

        fn backup(&self, name: &str, reason: &str) -> PathBuf {
            let path = self.0.join("db_backups").join(name);
            let stage = self.0.with_extension("stage");
            archive::create_backup(
                &self.0,
                &stage,
                &path,
                reason,
                "2026-12-17T00:00:00Z",
                "2026-12-17T00:00:00Z",
            )
            .unwrap();
            path
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(self.0.with_extension("stage"));
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn keeps_current_and_previous_verified_monitor_only() {
        let root = Scratch::new();
        let old = root.backup("db_monitor_v1_10_1.zip", "source_monitor");
        let previous = root.backup("db_monitor_v1_20_1.zip", "source_monitor");
        let manual = root.backup("db_manual.zip", "manual");
        let wrong_reason = root.backup("db_monitor_v1_25_1.zip", "manual");
        let legacy = root.backup("db_m08_1_2.zip", "startup");
        // New wall-clock time may be earlier than prior timestamps.
        let current = root.backup("db_monitor_v1_5_1.zip", "source_monitor");
        let dir = root.0.join("db_backups");
        let corrupt = dir.join("db_monitor_v1_30_1.zip");
        fs::write(&corrupt, b"not a zip").unwrap();

        rotate(&dir, &current).unwrap();
        assert!(!old.exists());
        for kept in [
            &current,
            &previous,
            &manual,
            &legacy,
            &wrong_reason,
            &corrupt,
        ] {
            assert!(kept.is_file());
        }
        assert!(verified(&current) && verified(&previous));
        // A corrupt new snapshot must not authorize any deletion.
        assert!(rotate(&dir, &corrupt).is_err());
        assert!(previous.is_file());
        fs::write(dir.join("restore_pending.json"), b"pending").unwrap();
        assert!(rotate(&dir, &current).is_err());
        assert!(previous.is_file());
    }
}
