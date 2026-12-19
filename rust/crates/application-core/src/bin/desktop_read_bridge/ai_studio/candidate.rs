//! Read selected source revisions and persist a one-shot intent and response.
use fuul_storage_core::{
    project_store::fixture_write::{ChapterIdentity, FixtureWriteSession, TranslationSource},
    Result,
};
use serde_json::{json, Value};
use std::{
    fs::{self, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
};

pub(super) fn directory(root: &Path) -> Result<PathBuf> {
    let path = root.join(".fuul-ai-studio-candidates");
    match fs::create_dir(&path) {
        Ok(()) => {}
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {}
        Err(error) => return Err(error.into()),
    }
    let meta = fs::symlink_metadata(&path)?;
    if !meta.is_dir() || meta.file_type().is_symlink() || path.canonicalize()? != path {
        return Err("invalid AI Studio candidate directory".into());
    }
    Ok(path)
}

pub(super) fn record(path: &Path, value: &Value) -> Result<()> {
    let mut file = OpenOptions::new().write(true).create_new(true).open(path)?;
    serde_json::to_writer(&mut file, value)?;
    file.write_all(b"\n")?;
    file.sync_all()?;
    Ok(())
}

pub(super) fn chapter_path(root: &Path, source: &TranslationSource) -> PathBuf {
    let key = source.identity();
    root.join(format!(
        "{}-{}-{}-{}-{}",
        key.account,
        key.project,
        key.source,
        key.chapter,
        source.source_hash()
    ))
}

fn binding(source: &TranslationSource) -> Value {
    let key = source.identity();
    json!({"account":key.account,"project":key.project,"source":key.source,
        "chapter":key.chapter,"source_hash":source.source_hash(),"revisions":source.revisions()})
}

pub(super) fn intent(path: &Path, source: &TranslationSource, model: &str) -> Result<()> {
    fs::create_dir(path)
        .map_err(|_| "retained AI Studio attempt exists; review before resending")?;
    record(
        &path.join("intent.json"),
        &json!({"state":"SUBMIT_INTENT","binding":binding(source),"model":model}),
    )
}

pub(super) fn unchanged(root: &Path, source: &TranslationSource) -> bool {
    TranslationSource::review(root, source.identity()).is_ok_and(|value| {
        value.source_hash() == source.source_hash() && value.revisions() == source.revisions()
    })
}

pub(super) fn response(
    path: &Path,
    root: &Path,
    source: &TranslationSource,
    model: &str,
    text: &str,
) -> Result<Value> {
    let unchanged = unchanged(root, source);
    let receipt = json!({
        "state":if unchanged {"REVIEW_REQUIRED"} else {"SOURCE_CHANGED"},
        "binding":binding(source),"model":model,"text":text,"database_saved":false
    });
    record(&path.join("response.json"), &receipt)?;
    let draft = path.join(format!("Глава {}.txt", source.identity().chapter));
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&draft)?;
    file.write_all(text.as_bytes())?;
    file.sync_all()?;
    Ok(
        json!({"chapter":source.identity().chapter,"state":receipt["state"],
        "candidate":path.join("response.json"),"draft":draft,"database_saved":false}),
    )
}

pub(super) fn review(
    root: &Path,
    scope: [i64; 3],
    chapters: &[i64],
) -> Result<Vec<TranslationSource>> {
    let mut result = Vec::new();
    for &chapter in chapters {
        let key = ChapterIdentity {
            account: scope[0],
            project: scope[1],
            source: scope[2],
            chapter,
        };
        result.push(TranslationSource::review(root, key)?);
    }
    Ok(result)
}

// The database commit is authoritative. A failed auxiliary receipt must
// never report a committed translation as unsaved.
fn confirm_saved(
    receipt: &mut Value,
    persist: impl FnOnce() -> Result<()>,
) -> Result<()> {
    receipt["state"] = json!("DATABASE_SAVED");
    receipt["database_saved"] = json!(true);
    persist().map_err(|error| {
        format!("translation saved in database, but local receipt failed: {error}").into()
    })
}

pub(super) fn save(
    path: &Path,
    root: &Path,
    source: &TranslationSource,
    model: &str,
    text: &str,
    receipt: &mut Value,
) -> Result<()> {
    let timestamp =
        chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(root, &timestamp)?;
    writer.commit_web_translation(source, model, text)?;
    confirm_saved(receipt, || {
        record(
            &path.join("database_saved.json"),
            &json!({"state":"DATABASE_SAVED","binding":binding(source),"quality_review_required":true}),
        )
    })
}

#[cfg(test)]
mod tests {
    use super::{confirm_saved, json};

    #[test]
    fn database_success_survives_auxiliary_receipt_failure() {
        let mut receipt = json!({"state":"REVIEW_REQUIRED","database_saved":false});
        let error = confirm_saved(&mut receipt, || Err("simulated receipt failure".into()))
            .unwrap_err();
        assert_eq!(receipt["state"], "DATABASE_SAVED");
        assert_eq!(receipt["database_saved"], true);
        assert!(error.to_string().contains("translation saved in database"));
    }

    #[test]
    fn successful_receipt_reports_confirmed_database_commit() {
        let mut receipt = json!({"state":"REVIEW_REQUIRED","database_saved":false});
        confirm_saved(&mut receipt, || Ok(())).unwrap();
        assert_eq!(receipt["state"], "DATABASE_SAVED");
        assert_eq!(receipt["database_saved"], true);
    }
}
