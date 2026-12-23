//! Explicit promotion of a terminal, project-bound glossary session.
mod card_view;
mod files;
mod manual;
mod mirror;
mod promotion;
mod translation_view;
pub use promotion::GlossaryProject;
pub use translation_view::ProjectGlossary;

pub(super) fn card_snapshot(db: &Path, project: i64, mirror: &[Value]) -> Value {
    card_view::snapshot(db, project, mirror)
}

pub(super) fn manual_pending(root: &Path) -> Result<bool> {
    card_view::pending(root)
}

pub(super) fn recover_manual(conn: &mut Connection, root: &Path) -> Result<()> {
    manual::recover(conn, root)
}

pub(super) fn save_manual(
    conn: &mut Connection,
    root: &Path,
    account: i64,
    project: i64,
    expected: &str,
    changes: &[Value],
) -> Result<()> {
    manual::save_manual(conn, root, account, project, expected, changes)
}

use crate::Result;
use rusqlite::Connection;
use serde_json::Value;
use std::path::Path;

#[cfg(test)]
mod tests;

pub(super) fn consistency_glossary(
    db: &Path,
    conn: &Connection,
    project: i64,
) -> Result<Option<(Vec<Value>, std::collections::BTreeSet<String>)>> {
    translation_view::consistency_glossary(db, conn, project)
}

pub(super) fn consistency_quality_folder(
    db: &Path,
    project: i64,
) -> Result<Option<std::path::PathBuf>> {
    card_view::checked_folder(db, project)
}
