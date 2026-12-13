//! Read only the original provider catalogue and explicitly selected copied
//! settings. Credentials stay in the original settings file, not CLI or JSONL.
use fuul_application_core::{database_translation::DatabaseChapterJob, desktop_key_review};
use fuul_storage_core::{
    project_store::{fixture_write::ChapterIdentity, ProjectGlossary},
    rpd_ledger::key_hash,
    Result,
};
use serde::Deserialize;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::{self, BufRead, Read},
    path::{Path, PathBuf},
};

const PROVIDERS: &str = include_str!(
    "../../../../../../../src/full_cycle_app/resources/translation/api_providers.json"
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct ConfigFile {
    consent: String,
    account: i64,
    project: i64,
    source: i64,
    chapter: i64,
    source_hash: String,
    xhtml_sha256: String,
    pub(super) model_id: String,
    key_sha256: String,
    pub(super) request: Value,
    pub(super) proxy: Value,
    pub(super) custom_prompt: String,
    pub(super) glossary_context: String,
    pub(super) glossary: Vec<Value>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Draft {
    model_id: String,
    key_sha256: Option<String>,
    glossary_sha256: Option<String>,
    request: Value,
    custom_prompt: String,
}

fn read_draft(expected: &str) -> Result<Draft> {
    const LIMIT: u64 = 256 * 1024;
    let mut line = Vec::new();
    io::stdin()
        .lock()
        .take(LIMIT + 2)
        .read_until(b'\n', &mut line)?;
    if line.pop() != Some(b'\n') {
        return Err("missing live draft delimiter".into());
    }
    if line.last() == Some(&b'\r') {
        line.pop();
    }
    if line.len() as u64 > LIMIT
        || !digest(expected)
        || format!("{:x}", Sha256::digest(&line)) != expected
    {
        return Err("live draft review changed".into());
    }
    serde_json::from_slice(&line).map_err(|_| "invalid live translation draft".into())
}

fn ordinary(path: &Path) -> Result<fs::Metadata> {
    let meta = fs::symlink_metadata(path)?;
    if meta.file_type().is_symlink() || path.canonicalize()? != path {
        return Err("redirected live pilot path".into());
    }
    Ok(meta)
}

fn read_bytes(path: &Path, max: u64) -> Result<Vec<u8>> {
    let meta = ordinary(path)?;
    if !meta.is_file() || meta.len() > max {
        return Err("invalid or oversized live pilot file".into());
    }
    let bytes = fs::read(path)?;
    if bytes.len() as u64 > max {
        return Err("oversized live pilot file".into());
    }
    Ok(bytes)
}

pub(super) fn read(path: &Path, max: u64) -> Result<Value> {
    serde_json::from_slice(&read_bytes(path, max)?).map_err(|_| "invalid live pilot JSON".into())
}

fn digest(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|b| b.is_ascii_hexdigit())
}

impl ConfigFile {
    pub(super) fn load(root: &Path, key: ChapterIdentity, expected: Option<&str>) -> Result<Self> {
        let bytes = read_bytes(&root.join(".fuul-translation-live.json"), 1024 * 1024)?;
        if let Some(expected) = expected {
            if !digest(expected) || format!("{:x}", Sha256::digest(&bytes)) != expected {
                return Err("live pilot review changed".into());
            }
        }
        let config: Self =
            serde_json::from_slice(&bytes).map_err(|_| "invalid live pilot configuration")?;
        config.validate(key)?;
        config.provider()?;
        Ok(config)
    }

    pub(super) fn apply_draft(
        &mut self,
        key: ChapterIdentity,
        expected: &str,
    ) -> Result<Option<String>> {
        let draft = read_draft(expected)?;
        self.model_id = draft.model_id;
        if let Some(key) = draft.key_sha256 {
            self.key_sha256 = key;
        }
        self.request = draft.request;
        self.custom_prompt = draft.custom_prompt;
        self.validate(key)?;
        self.provider()?;
        if draft
            .glossary_sha256
            .as_deref()
            .is_some_and(|value| !digest(value))
        {
            return Err("invalid project glossary revision".into());
        }
        Ok(draft.glossary_sha256)
    }

    fn validate(&self, key: ChapterIdentity) -> Result<()> {
        if self.consent != "SEND_SELECTED_CHAPTER_TO_GEMINI_ONCE"
            || (self.account, self.project, self.source, self.chapter)
                != (key.account, key.project, key.source, key.chapter)
            || !digest(&self.source_hash)
            || !digest(&self.xhtml_sha256)
            || !digest(&self.key_sha256)
            || self.custom_prompt.trim().is_empty()
            || self.custom_prompt.len() > 32768
            || self.glossary_context.len() > 200000
            || self.glossary.len() > 4096
            || self.proxy["enabled"].as_bool().is_none()
        {
            return Err("invalid live translation consent or scope".into());
        }
        let request = self
            .request
            .as_object()
            .ok_or("invalid live request settings")?;
        let allowed = [
            "stream",
            "temperature",
            "temperature_override",
            "thinking_enabled",
            "thinking_level",
            "thinking_budget",
        ];
        if request.keys().any(|key| !allowed.contains(&key.as_str()))
            || self.request["stream"].as_bool().is_none()
        {
            return Err("unsupported live request settings".into());
        }
        Ok(())
    }

    pub(super) fn verify_job(&self, job: &DatabaseChapterJob) -> Result<()> {
        if self.source_hash != job.source_hash() || self.xhtml_sha256 != job.xhtml_hash() {
            return Err("live pilot source revision changed".into());
        }
        Ok(())
    }

    pub(super) fn provider(&self) -> Result<Value> {
        let all: Value = serde_json::from_str(PROVIDERS)?;
        let mut provider = all["gemini"].clone();
        let models = provider["models"]
            .as_object_mut()
            .ok_or("missing Gemini catalogue")?;
        models.retain(|_, model| model["id"] == self.model_id && model["legacy_model"] != true);
        if models.len() != 1 {
            return Err("selected live Gemini model unavailable in original catalogue".into());
        }
        // Exactly the approved model, never a fallback to a different tier.
        provider["model_failover"] = Value::Null;
        Ok(provider)
    }

    pub(super) fn selected_key(&self, path: &Path) -> Result<String> {
        let settings = read(path, 8 * 1024 * 1024)?;
        let rows = settings["api_keys_with_status"]
            .as_array()
            .ok_or("copied profile requires migrated key settings")?;
        let mut matches = rows.iter().filter_map(|row| {
            let key = row["key"].as_str()?;
            (row["provider"] == "gemini" && key_hash(key) == self.key_sha256).then_some(key)
        });
        let key = matches.next().ok_or("selected Gemini key not found")?;
        if matches.next().is_some() {
            return Err("ambiguous selected Gemini key".into());
        }
        Ok(key.to_owned())
    }
}

pub(super) fn verify_review_root(root: &Path) -> Result<()> {
    if !root
        .file_name()
        .and_then(|name| name.to_str())
        .is_some_and(|name| name.starts_with("fuul-native-"))
        || read_bytes(&root.join(".fuul-test-profile"), 32)? != b"disposable\n"
    {
        return Err("disposable review profile required".into());
    }
    ordinary(&root.join("projects.sqlite3"))?;
    Ok(())
}

pub(super) fn profile_files(root: &Path) -> Result<(PathBuf, PathBuf)> {
    let directory = root.join("gemini");
    if !ordinary(&directory)?.is_dir() {
        return Err("missing copied Gemini profile".into());
    }
    let settings = directory.join("settings.json");
    let ledger = directory.join("rpd_ledger.sqlite3");
    for path in [&settings, &ledger] {
        if !ordinary(path)?.is_file() {
            return Err("live pilot requires existing settings and RPD ledger".into());
        }
    }
    for name in [
        "settings.json.lock",
        "rpd_ledger.sqlite3-wal",
        "rpd_ledger.sqlite3-shm",
        "rpd_ledger.sqlite3-journal",
    ] {
        let path = directory.join(name);
        match fs::symlink_metadata(&path) {
            Ok(_) if ordinary(&path)?.is_file() => {}
            Ok(_) => return Err("invalid live pilot sidecar".into()),
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
        }
    }
    Ok((settings, ledger))
}

pub(super) fn key_review(
    root: &Path,
    key: ChapterIdentity,
    expected: Option<&str>,
) -> Result<Value> {
    let root = root.canonicalize()?;
    verify_review_root(&root)?;
    ConfigFile::load(&root, key, expected)?;
    let (settings, ledger) = profile_files(&root)?;
    let rows = read(&settings, 8 * 1024 * 1024)?;
    let mut review = desktop_key_review::snapshot(&rows, &ledger)?;
    review["glossary"] = ProjectGlossary::load(
        &root.join("projects.sqlite3"),
        [key.account, key.project, key.source, key.chapter],
    )?
    .summary();
    Ok(review)
}
