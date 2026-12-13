//! Immutable, manifest-bound offline batch commit evidence.
//! An intent without a verified receipt is a HOLD, not automatic retry authority.
use fuul_storage_core::{project_store::desktop_read::chapter_view, Result};
use serde_json::{json, Value};
use std::{
    fs::{self, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
};

pub(super) struct Journal {
    directory: PathBuf,
    database: PathBuf,
    scope: [i64; 3],
    digest: String,
}

fn regular(path: &Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(meta)
            if meta.is_file()
                && !meta.file_type().is_symlink()
                && meta.len() <= 65536
                && path.canonicalize()? == path =>
        {
            Ok(true)
        }
        Ok(_) => Err("invalid batch journal file".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

fn read(path: &Path) -> Result<Value> {
    if !regular(path)? {
        return Err("missing batch journal evidence".into());
    }
    let bytes = fs::read(path)?;
    if bytes.len() > 65536 {
        return Err("oversized batch journal evidence".into());
    }
    Ok(serde_json::from_slice(&bytes)?)
}

fn write_once(path: &Path, value: &Value) -> Result<()> {
    let mut file = OpenOptions::new().create_new(true).write(true).open(path)?;
    file.write_all(&serde_json::to_vec(value)?)?;
    file.sync_all()?;
    #[cfg(unix)]
    fs::File::open(path.parent().ok_or("missing journal parent")?)?.sync_all()?;
    Ok(())
}

fn chapter(fixture: &Value) -> Result<i64> {
    fixture["chapter_index"]
        .as_i64()
        .filter(|value| *value > 0)
        .ok_or_else(|| "invalid journal chapter".into())
}

impl Journal {
    pub(super) fn new(root: &Path, scope: [i64; 3], digest: &str) -> Self {
        Self {
            directory: root.join(format!(".fuul-batch-{digest}")),
            database: root.join("projects.sqlite3"),
            scope,
            digest: digest.to_owned(),
        }
    }

    fn header(&self, total: usize) -> Value {
        json!({"version":1,"scope":self.scope,"manifest_sha256":self.digest,"total":total})
    }

    fn check_directory(&self) -> Result<()> {
        let meta = fs::symlink_metadata(&self.directory)?;
        if !meta.is_dir()
            || meta.file_type().is_symlink()
            || self.directory.canonicalize()? != self.directory
        {
            return Err("invalid batch journal directory".into());
        }
        Ok(())
    }

    pub(super) fn start(&self, total: usize) -> Result<()> {
        fs::create_dir(&self.directory)?;
        self.check_directory()?;
        write_once(&self.directory.join("manifest.json"), &self.header(total))
    }

    fn path(&self, index: i64, suffix: &str) -> PathBuf {
        self.directory.join(format!("{index}-{suffix}.json"))
    }

    fn intent(&self, fixture: &Value) -> Value {
        json!({"chapter_index":fixture["chapter_index"],"source_hash":fixture["source_hash"],
            "xhtml_sha256":fixture["xhtml_sha256"],"manifest_sha256":self.digest})
    }

    pub(super) fn begin(&self, fixture: &Value) -> Result<()> {
        self.check_directory()?;
        write_once(
            &self.path(chapter(fixture)?, "intent"),
            &self.intent(fixture),
        )
    }

    fn database_revision(&self, fixture: &Value, receipt: &Value) -> Result<Value> {
        let index = chapter(fixture)?;
        let [account, project, source] = self.scope;
        let snapshot =
            chapter_view::translation_snapshot(&self.database, account, project, source, index)?;
        let row = &snapshot["chapter"];
        if receipt["status"] != "DATABASE_SAVED"
            || receipt["chapter_index"] != index
            || receipt["source_hash"] != fixture["source_hash"]
            || receipt["revision_id"].as_i64().is_none_or(|id| id <= 0)
            || row["translation_revision_id"] != receipt["revision_id"]
            || row["translation_status"] != "translated"
            || row["translation_quality_status"] != "deterministic_accepted"
            || row["translation_edited_at"].as_str() != Some("")
            || row["publish_status"].as_str() != Some("")
        {
            return Err("batch saved chapter no longer matches accepted result".into());
        }
        Ok(snapshot["revision"].clone())
    }

    pub(super) fn saved(&self, fixture: &Value, receipt: &Value) -> Result<()> {
        let index = chapter(fixture)?;
        let token = self.database_revision(fixture, receipt)?;
        write_once(
            &self.path(index, "saved"),
            &json!({"receipt":receipt,"database_revision":token}),
        )
    }

    pub(super) fn resume(&self, chapters: &[Value]) -> Result<Vec<Value>> {
        self.check_directory()?;
        if read(&self.directory.join("manifest.json"))? != self.header(chapters.len()) {
            return Err("batch journal manifest differs".into());
        }
        let mut saved = Vec::new();
        for (position, fixture) in chapters.iter().enumerate() {
            let index = chapter(fixture)?;
            let intent = self.path(index, "intent");
            let evidence = self.path(index, "saved");
            if !regular(&evidence)? {
                if regular(&intent)? {
                    return Err("HOLD: unresolved batch commit intent".into());
                }
                continue;
            }
            if saved.len() != position || read(&intent)? != self.intent(fixture) {
                return Err("batch journal is not a verified prefix".into());
            }
            let record = read(&evidence)?;
            let receipt = &record["receipt"];
            if self.database_revision(fixture, receipt)? != record["database_revision"] {
                return Err("batch saved database revision changed".into());
            }
            saved.push(receipt.clone());
        }
        Ok(saved)
    }
}
