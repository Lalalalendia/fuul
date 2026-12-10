//! Audit only the exact revision actually mapped and written to the project.
//! Do not retain the map lock or SQLite connection during provider I/O.
use super::paths::{self, Target};
use crate::{
    quality_store::{AuditSnapshot, QualityStore},
    settings_io, Result,
};
use fuul_source_core::epub_import;
use serde_json::Value;
use std::path::Path;

mod repair;

pub struct AuditLocation<'a> {
    pub project: &'a Path,
    pub output_directory: &'a Path,
    pub epub: &'a str,
    pub chapter: &'a str,
    pub suffix: &'a str,
}

impl AuditLocation<'_> {
    fn target(&self) -> Result<Target> {
        Target::new(
            self.project,
            self.output_directory,
            self.epub,
            self.chapter,
            self.suffix,
        )
    }

    fn current(&self, target: &Target, snapshot: &AuditSnapshot) -> Result<bool> {
        let row = snapshot.row();
        if row["original_path"] != self.chapter || row["version_suffix"] != self.suffix {
            return Ok(false);
        }
        let map = paths::read_map(&target.map)?;
        if map[self.chapter][self.suffix] != target.relative {
            return Ok(false);
        }
        let html = row["translated_content"]
            .as_str()
            .ok_or("missing audit translation")?;
        if !paths::same_output(&target.output, html)? {
            return Ok(false);
        }
        Ok(row["source_content"]
            == epub_import::read_original_chapter(Path::new(self.epub), self.chapter)?)
    }

    pub fn load(&self, revision: i64) -> Result<Option<AuditSnapshot>> {
        let target = self.target()?;
        let _lock = settings_io::lock(&target.map)?;
        let store = QualityStore::open(&target.root)?;
        let Some(snapshot) = store.audit_snapshot(revision)? else {
            return Ok(None);
        };
        Ok(self.current(&target, &snapshot)?.then_some(snapshot))
    }

    /// Check mapped file and original again under the project lock, then
    /// apply the existing immutable source/provenance/quality-state CAS.
    pub fn persist(
        &self,
        snapshot: &AuditSnapshot,
        audit: &Value,
        now: f64,
    ) -> Result<Option<String>> {
        let target = self.target()?;
        let _lock = settings_io::lock(&target.map)?;
        if !self.current(&target, snapshot)? {
            return Ok(None);
        }
        let mut store = QualityStore::open(&target.root)?;
        if store
            .persist_audit_if_current(snapshot, audit, now)?
            .is_none()
        {
            return Ok(None);
        }
        let row = store
            .revision(snapshot.revision_id())?
            .ok_or("missing audited revision")?;
        Ok(Some(
            row["quality_status"]
                .as_str()
                .ok_or("missing quality status")?
                .to_owned(),
        ))
    }
}
