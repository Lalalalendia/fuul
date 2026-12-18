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

pub(super) fn save(
    path: &Path,
    root: &Path,
    source: &TranslationSource,
    model: &str,
    text: &str,
) -> Result<()> {
    let timestamp =
        chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(root, &timestamp)?;
    writer.commit_web_translation(source, model, text)?;
    record(
        &path.join("database_saved.json"),
        &json!({"state":"DATABASE_SAVED","binding":binding(source),"quality_review_required":true}),
    )
}
