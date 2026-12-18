//! Scoped write authority for admitted native workspaces and isolated fixtures.
//! The locks coordinate native sessions, not the frozen Python app.
use super::super::{base::ProjectStore, desktop_read::chapter_view, glossary_ops};
use super::startup;
use crate::{workspace_profile, Result};
use rusqlite::{params, TransactionBehavior};
use std::{
    fs::{self, File, OpenOptions},
    io::Read,
    path::{Path, PathBuf},
};

pub(super) fn regular(path: &Path) -> Result<()> {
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

/// Drop the connection before releasing the file lock (field declaration order).
pub struct FixtureWriteSession {
    pub(super) store: ProjectStore,
    pub(super) root: PathBuf,
    pub(super) _lease: File,
}

impl FixtureWriteSession {
    /// A native user profile must be explicitly admitted first. Otherwise
    /// the original disposable marker and naming checks still apply.
    pub fn open(root: &Path, timestamp: &str) -> Result<Self> {
        Self::open_with_snapshot(root, timestamp, false)
    }

    /// Background monitor backups are isolated from ordinary/manual snapshots.
    /// The same verified startup and recovery checks still apply.
    pub fn open_monitor(root: &Path, timestamp: &str) -> Result<Self> {
        Self::open_with_snapshot(root, timestamp, true)
    }

    fn open_with_snapshot(root: &Path, timestamp: &str, monitor: bool) -> Result<Self> {
        let root = root.canonicalize()?;
        let live = workspace_profile::is_live(&root)?;
        let lease = if live {
            workspace_profile::live_writer_lock(&root)?
        } else {
            acquire_lease(&root)?
        };
        let database = root.join("projects.sqlite3");
        regular(&database)?;
        if live {
            startup::prepare_live(&root, &lease)?;
        } else {
            startup::prepare_snapshot(&root, timestamp, &lease, monitor)?;
        }
        // Opening the existing schema does not run a migration.
        let mut store = ProjectStore::open_existing(&database)?;
        glossary_ops::recover_manual(&mut store.conn, &root)?;
        Ok(Self {
            store,
            root,
            _lease: lease,
        })
    }

    pub fn edit_glossary(
        &mut self,
        account: i64,
        project: i64,
        expected: &str,
        changes: &[serde_json::Value],
    ) -> Result<()> {
        glossary_ops::save_manual(
            &mut self.store.conn,
            &self.root,
            account,
            project,
            expected,
            changes,
        )
    }

    pub fn writes_available(&self) -> bool {
        startup::writes_available(&self.root)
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
        if expected.len() != 64
            || super::super::base::clean(text).is_empty()
            || text.len() > 200_000
        {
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
                 parse_status=CASE WHEN parse_status='fuul_toc' THEN 'saved' ELSE parse_status END,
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
        if super::super::base::clean(&text).is_empty() {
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
        super::super::chapter_ops::save_edit_in(&tx, source, chapter, &html, &text)?;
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
