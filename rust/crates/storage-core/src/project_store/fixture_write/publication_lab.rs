//! Explicit additional marker for the recorded publication laboratory only.
use super::session::{regular, FixtureWriteSession};
use crate::{project_store::ProjectStore, Result};
use std::fs;

impl FixtureWriteSession {
    pub fn recorded_publication_store(&mut self) -> Result<&mut ProjectStore> {
        let marker = self.root.join(".fuul-publication-lab");
        regular(&marker)?;
        if fs::metadata(&marker)?.len() != 26
            || fs::read(&marker)? != b"recorded-publication-only\n"
            || !self.writes_available()
        {
            return Err("recorded publication laboratory marker required".into());
        }
        Ok(&mut self.store)
    }
}
