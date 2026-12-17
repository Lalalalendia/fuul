//! Explicit additional marker for the recorded publication laboratory only.
use super::session::{regular, FixtureWriteSession};
use crate::{
    project_store::{erolate, ProjectStore},
    Result,
};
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

    /// An independent reader for the recorded editor, even with a writer
    /// already held by the lab. Never expose a general-purpose DB connection.
    pub fn recorded_erolate_intent_committed(
        root: &Path,
        link: i64,
        project: i64,
        chapter: i64,
    ) -> Result<()> {
        Self::check_recorded_publication(root)?;
        erolate::committed_intent(root, link, project, chapter)
    }

    /// Ordinary copy only; the worker must still obtain explicit consent
    /// and verify the live site account and chapter scope.
    pub fn workspace_publication_store(&mut self) -> Result<&mut ProjectStore> {
        let marker = self.root.join(".fuul-workspace-ready");
        regular(&marker)?;
        if self.root.file_name().and_then(|n| n.to_str()) != Some("fuul-native-workspace")
            || fs::metadata(&marker)?.len() != 24
            || fs::read(&marker)? != b"FUUL local workspace v1\n"
            || !self.writes_available()
        {
            return Err("ordinary workspace required".into());
        }
        match fs::symlink_metadata(self.root.join(".fuul-publication-lab")) {
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(&mut self.store),
            _ => Err("recorded publication profile refused".into()),
        }
    }

    pub fn recorded_publication_store(&mut self) -> Result<&mut ProjectStore> {
        Self::check_recorded_publication(&self.root)?;
        if !self.writes_available() {
            return Err("pending local recovery prevents recorded publication".into());
        }
        Ok(&mut self.store)
    }
}
