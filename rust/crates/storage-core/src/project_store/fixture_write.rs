//! Candidate write authority for explicitly disposable, isolated profiles only.
//! The marker lock coordinates native candidates, not the frozen Python app.
mod project_controls;

use super::{desktop_read::chapter_view, ProjectStore};
use crate::{archive, Result};
use rusqlite::{params, TransactionBehavior};
use std::{
    fs::{self, File, OpenOptions},
    io::Read,
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

fn absent(path: &Path) -> Result<()> {
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
        Ok(_) => Err("pending restore or recovery journal; write startup blocked".into()),
    }
}

fn regular(path: &Path) -> Result<()> {
    let meta = fs::symlink_metadata(path)?;
    if !meta.is_file() || meta.file_type().is_symlink() || path.canonicalize()? != path {
        return Err("nonregular or redirected fixture file".into());
    }
    Ok(())
}

fn acquire_lease(root: &Path) -> Result<File> {
    if !root
        .file_name()
        .and_then(|name| name.to_str())
        .is_some_and(|name| name.starts_with("fuul-native-"))
    {
        return Err("write candidate requires a named disposable fixture".into());
    }
    let marker = root.join(".fuul-test-profile");
    regular(&marker)?;
    let mut lease = OpenOptions::new().read(true).write(true).open(&marker)?;
    lease.try_lock()?;
    let mut contents = Vec::new();
    (&mut lease).take(32).read_to_end(&mut contents)?;
    if contents != b"disposable\n" {
        return Err("write candidate requires a disposable marker".into());
    }
    Ok(lease)
}

fn prepare_snapshot(root: &Path, timestamp: &str) -> Result<()> {
    absent(&root.join(".fuul_restore_txn"))?;
    let backup_dir = root.join("db_backups");
    if !backup_dir.exists() {
        fs::create_dir(&backup_dir)?;
    }
    if !backup_dir.is_dir() || backup_dir.canonicalize()? != backup_dir {
        return Err("redirected backup directory".into());
    }
    absent(&backup_dir.join("restore_pending.json"))?;
    let nonce = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
    let unique = format!("{}_{}", std::process::id(), nonce);
    let stage = root.with_file_name(format!("fuul-write-stage-{unique}"));
    let backup = backup_dir.join(format!("db_m08_{unique}.zip"));
    let result = archive::create_backup(root, &stage, &backup, "startup", timestamp, timestamp)?;
    if result["manifest"]["database_count"].as_u64().unwrap_or(0) == 0
        || !result["cleanup_warning"].is_null()
        || archive::verify_archive(&backup)? != result["manifest"]
    {
        return Err("verified startup snapshot required".into());
    }
    Ok(())
}

/// Drop the connection before releasing the file lock (field declaration order).
pub struct FixtureWriteSession {
    store: ProjectStore,
    _lease: File,
}

impl FixtureWriteSession {
    /// This is deliberately not a production profile opener. The caller must
    /// isolate the fixture from Python and all noncooperating applications.
    pub fn open(root: &Path, timestamp: &str) -> Result<Self> {
        let root = root.canonicalize()?;
        let lease = acquire_lease(&root)?;
        let database = root.join("projects.sqlite3");
        regular(&database)?;
        prepare_snapshot(&root, timestamp)?;
        // Never open a writable connection until startup checks and backup pass.
        let store = ProjectStore::open_existing(&database)?;
        Ok(Self {
            store,
            _lease: lease,
        })
    }

    /// Compare the loaded revision inside the same immediate transaction.
    /// Only the separate edited source copy and the original stale flag change.
    pub fn edit_source(
        &mut self,
        account: i64,
        project: i64,
        source: i64,
        chapter: i64,
        expected: &str,
        text: &str,
    ) -> Result<()> {
        if expected.len() != 64 || super::base::clean(text).is_empty() || text.len() > 200_000 {
            return Err("invalid source edit".into());
        }
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let row = chapter_view::source_row(&tx, account, project, source, chapter)?;
        if chapter_view::revision(&row)? != expected {
            return Err("chapter changed since opening".into());
        }
        let changed = tx.execute(
            "UPDATE source_chapters SET edited_source_text=?1,edited_text_len=?2,
                 edited_at=CURRENT_TIMESTAMP,
                 translation_status=CASE WHEN translated_text<>'' THEN 'stale' ELSE translation_status END,
                 updated_at=CURRENT_TIMESTAMP
             WHERE project_source_id=?3 AND chapter_index=?4",
            params![text, text.chars().count() as i64, source, chapter],
        )?;
        if changed != 1 {
            return Err("source edit affected unexpected rows".into());
        }
        tx.commit()?;
        Ok(())
    }

    /// Reuse the canonical manual-edit persistence path after verifying the
    /// loaded revision under the same immediate transaction. The HTML, rather
    /// than a second caller-supplied text body, is the input authority.
    pub fn edit_translation(
        &mut self,
        account: i64,
        project: i64,
        source: i64,
        chapter: i64,
        expected: &str,
        html: &str,
    ) -> Result<()> {
        if expected.len() != 64 || html.len() > 200_000 {
            return Err("invalid translation edit".into());
        }
        let (html, text, _) = fuul_source_core::publish_text::remove_duplicate(html);
        if super::base::clean(&text).is_empty() {
            return Err("empty translation edit".into());
        }
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let row = chapter_view::translation_row(&tx, account, project, source, chapter)?;
        if chapter_view::revision(&row)? != expected {
            return Err("chapter changed since opening".into());
        }
        super::chapter_ops::save_edit_in(&tx, source, chapter, &html, &text)?;
        tx.commit()?;
        Ok(())
    }

    /// Scoped compare/update in a single transaction: no row-index authority,
    /// no cross-account mutation and no change to unrelated project fields.
    pub fn set_pinned(&mut self, account: i64, id: i64, pinned: bool) -> Result<()> {
        if account < 0 || id <= 0 {
            return Err("invalid project identity".into());
        }
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let changed = tx.execute(
            "UPDATE projects SET is_pinned=?1 WHERE id=?2 AND account_id=?3",
            params![i64::from(pinned), id, account],
        )?;
        if changed != 1 {
            return Err("project not found in selected account".into());
        }
        tx.commit()?;
        Ok(())
    }
}

impl FixtureWriteSession {
    /// Check the exact selected account, project, source and fixture binding
    /// before launching any browser work. The guarded append repeats the
    /// ownership and URL/domain checks inside the insertion transaction.
    pub fn collection_binding(
        &self,
        scope: (i64, i64),
        source: i64,
        url: &str,
        domain: &str,
        last_index: i64,
    ) -> Result<()> {
        let (account, project) = scope;
        if account < 0 || project <= 0 || source <= 0 || last_index <= 0 {
            return Err("invalid collection scope".into());
        }
        let owner = self.store.get_project(project)?;
        let binding = self.store.get_source(source)?;
        if owner["account_id"].as_i64() != Some(account)
            || binding["project_id"].as_i64() != Some(project)
            || binding["source_url"] != url
            || binding["domain"] != domain
            || !binding["catalog_kind"].is_null()
            || binding["toc_count"]
                .as_i64()
                .is_none_or(|toc| toc < last_index)
        {
            return Err("collection source outside selected fixture scope".into());
        }
        Ok(())
    }

    pub fn append_collected_source(
        &mut self,
        scope: (i64, i64),
        source: i64,
        url: &str,
        domain: &str,
        items: &[serde_json::Value],
    ) -> Result<Vec<i64>> {
        self.store
            .append_scoped_missing_source_chapters(source, Some(scope), url, domain, items)
    }
}
