//! Explicit additional marker for the recorded publication laboratory only.
use super::session::{regular, FixtureWriteSession};
use crate::{project_store::ProjectStore, Result};
use std::{fs, path::Path};

impl FixtureWriteSession {
    pub fn check_recorded_publication(root: &Path) -> Result<()> {
        let marker = root.join(".fuul-publication-lab");
        regular(&marker)?;
        if fs::metadata(&marker)?.len() != 26
            || fs::read(&marker)? != b"recorded-publication-only\n"
        {
            return Err("recorded publication laboratory marker required".into());
        }
        Ok(())
    }

    pub fn recorded_publication_store(&mut self) -> Result<&mut ProjectStore> {
        Self::check_recorded_publication(&self.root)?;
        if !self.writes_available() {
            return Err("pending local recovery prevents recorded publication".into());
        }
        Ok(&mut self.store)
    }
}
