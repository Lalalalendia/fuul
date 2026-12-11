//! Shared export request and result; no dependencies on implementation modules.
use std::{collections::BTreeMap, path::PathBuf};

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
