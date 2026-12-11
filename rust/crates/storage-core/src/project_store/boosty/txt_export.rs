//! Offline lossless export of already prepared Boosty parts.
mod directory;
mod part;
mod write;

use crate::{project_store::ProjectStore, Result};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::{Path, PathBuf},
};

pub struct TxtExportOptions<'a> {
    pub book_title: &'a str,
    pub rulate_book_id: i64,
    pub creator_slug: &'a str,
    pub project_id: i64,
    pub account_id: i64,
    /// Local timestamp from caller, in YYYYMMDD_HHMMSS format.
    pub timestamp: &'a str,
    pub level_names: &'a BTreeMap<i64, String>,
}

#[derive(Debug)]
pub struct TxtExportResult {
    pub directory: PathBuf,
    pub part_count: usize,
    pub char_count: usize,
}

fn prepare<'a>(rows: &'a [Value], options: &TxtExportOptions<'_>) -> Result<Vec<part::Part<'a>>> {
    if rows.is_empty() || options.book_title.trim().is_empty()
        || options.project_id <= 0 || options.account_id <= 0
    {
        return Err("missing Boosty TXT parts or book scope".into());
    }
    let mut prepared = Vec::with_capacity(rows.len());
    let mut numbers = BTreeSet::new();
    for row in rows {
        let item = part::Part::from_row(row, options)?;
        if !numbers.insert(item.number) {
            return Err("duplicate Boosty TXT part number".into());
        }
        prepared.push(item);
    }
    prepared.sort_by_key(|item| item.number);
    Ok(prepared)
}

/// Export an explicit batch, including unsaved previews. The callback reports
/// completed staged parts and may stop the operation by returning an error.
pub fn export_boosty_parts_txt(
    rows: &[Value],
    destination: &Path,
    options: &TxtExportOptions<'_>,
    progress: impl FnMut(usize, usize) -> Result<()>,
) -> Result<TxtExportResult> {
    let prepared = prepare(rows, options)?;
    let stage = directory::Stage::new(destination, options)?;
    let count = write::batch(stage.path(), &prepared, options, progress)?;
    let final_path = stage.commit()?;
    Ok(TxtExportResult {
        directory: final_path,
        part_count: prepared.len(),
        char_count: count,
    })
}

impl ProjectStore {
    /// Explicit selection only. By default never export a potentially sent
    /// part as ready for manual publishing; opt in for inspection instead.
    pub fn export_saved_boosty_parts_txt(
        &self,
        ids: &[i64],
        destination: &Path,
        options: &TxtExportOptions<'_>,
        inspection: bool,
        progress: impl FnMut(usize, usize) -> Result<()>,
    ) -> Result<TxtExportResult> {
        if ids.is_empty() || ids.iter().any(|id| *id <= 0)
            || ids.iter().collect::<BTreeSet<_>>().len() != ids.len()
        {
            return Err("invalid or duplicate selected Boosty post ID".into());
        }
        let tx = self.conn.unchecked_transaction()?;
        let mut rows = Vec::with_capacity(ids.len());
        for id in ids {
            let row = self.boosty_post(*id)?;
            if row.is_null() || row["project_id"] != options.project_id || row["account_id"] != options.account_id {
                return Err("missing or foreign Boosty TXT post".into());
            }
            if !inspection && (!matches!(row["status"].as_str(), Some("ready" | "failed"))
                || row["remote_url"] != "")
            {
                return Err("Boosty post requires explicit inspection export".into());
            }
            rows.push(row);
        }
        tx.commit()?;
        export_boosty_parts_txt(&rows, destination, options, progress)
    }
}

#[cfg(test)]
mod tests;
