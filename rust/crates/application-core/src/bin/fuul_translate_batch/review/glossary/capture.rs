//! Inert, secret-free source and glossary revision review.
use fuul_application_core::{
    database_translation::database_source_xhtml,
    desktop_key_review::{profile_files, snapshot, verify_review_root},
};
use fuul_source_core::{chapter_context::sha, epub_export};
use fuul_storage_core::{
    project_store::{desktop_read::chapter_view, ProjectGlossary},
    rpd_ledger::key_hash,
    Result,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
};

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Selection {
    pub(super) chapters: Vec<i64>,
    pub(super) model_id: String,
    pub(super) key_sha256: String,
    pub(super) max_requests: usize,
}

impl Selection {
    fn validate(&self) -> Result<()> {
        if !(1..=10).contains(&self.chapters.len())
            || self.chapters[0] <= 0
            || self.chapters.windows(2).any(|p| p[0] >= p[1])
            || !(1..=8).contains(&self.max_requests)
            || self.model_id.is_empty()
            || self.model_id.len() > 128
            || self.key_sha256.len() != 64
            || !self.key_sha256.bytes().all(|b| b.is_ascii_hexdigit())
        {
            return Err("invalid glossary selection or request cap".into());
        }
        Ok(())
    }
}

pub(super) struct Prepared {
    pub(super) selection: Selection,
    pub(super) identity: Value,
    pub(super) id: String,
    pub(super) initial: Vec<Value>,
    pub(super) book: epub_export::Book,
    pub(super) paths: Vec<String>,
}

pub(super) fn verify_root(root: &Path) -> Result<()> {
    verify_review_root(root)?;
    let marker = root.join(".fuul-workspace-ready");
    let meta = fs::symlink_metadata(&marker)?;
    if !meta.is_file()
        || marker.canonicalize()? != marker
        || meta.len() != 24
        || fs::read(&marker)? != b"FUUL local workspace v1\n"
    {
        return Err("ordinary isolated workspace required".into());
    }
    Ok(())
}

fn text(row: &Value) -> Result<&str> {
    let field = if row["edited_at"]
        .as_str()
        .is_some_and(|s| !s.trim().is_empty())
    {
        "edited_source_text"
    } else if row["normalized_source_text"]
        .as_str()
        .is_some_and(|s| !s.trim().is_empty())
    {
        "normalized_source_text"
    } else {
        "source_text"
    };
    row[field]
        .as_str()
        .filter(|s| !s.trim().is_empty() && s.len() <= 120_000)
        .ok_or_else(|| "empty or oversized glossary source".into())
}

fn chapter(db: &Path, scope: [i64; 3], index: i64) -> Result<(epub_export::Chapter, Value)> {
    let [account, project, source] = scope;
    let snapshot = chapter_view::source_snapshot(db, account, project, source, index)?;
    let row = &snapshot["chapter"];
    let title = row["chapter_title"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| format!("Chapter {index}"));
    let text = text(row)?;
    let filename = format!("chapters/chapter_{index:06}.xhtml");
    let content = database_source_xhtml(&title, text);
    let detail = json!({
        "chapter_index":index,"title":title,"source_bytes":text.len(),
        "source_chars":text.chars().count(),"revision":snapshot["revision"],
        "xhtml_sha256":sha(&content)
    });
    Ok((
        epub_export::Chapter {
            filename,
            title,
            content,
        },
        detail,
    ))
}

impl Prepared {
    pub(super) fn new(root: &Path, scope: [i64; 3], selection: Selection) -> Result<Self> {
        selection.validate()?;
        let db = root.join("projects.sqlite3");
        let [account, project, source] = scope;
        let glossary =
            ProjectGlossary::load(&db, [account, project, source, selection.chapters[0]])?;
        let mut book = epub_export::Book {
            title: format!("Glossary project {project}"),
            author: "Full Cycle App".into(),
            language: "zh".into(),
            uuid: "00000000-0000-0000-0000-000000000087".into(),
            chapters: Vec::new(),
            resources: Vec::new(),
            cover: None,
        };
        let mut details = Vec::new();
        let mut paths = Vec::new();
        let mut total = 0u64;
        for &index in &selection.chapters {
            let (chapter, detail) = chapter(&db, scope, index)?;
            total += detail["source_bytes"]
                .as_u64()
                .ok_or("invalid source size")?;
            if total > 120_000 {
                return Err("glossary selection exceeds 120000 source bytes".into());
            }
            paths.push(format!("OEBPS/{}", chapter.filename));
            book.chapters.push(chapter);
            details.push(detail);
        }
        let identity = json!({
            "scope":scope,"chapters":details,"glossary":glossary.summary(),
            "format":1,"merge_mode":"supplement"
        });
        let id = sha(&identity.to_string());
        Ok(Self {
            selection,
            identity,
            id,
            initial: glossary.rows().to_vec(),
            book,
            paths,
        })
    }

    pub(super) fn review(&self) -> Value {
        json!({"identity":self.identity,"job_id":self.id,"selection":self.selection})
    }

    /// Recheck live eligibility without reserving quota. Unlimited or unknown
    /// local capacity is not accepted by this small preview.
    pub(super) fn remaining(&self, root: &Path) -> Result<Option<i64>> {
        let (settings, ledger) = profile_files(root)?;
        let review = snapshot(&settings_json(&settings)?, &ledger)?;
        let rows = review["keys"].as_array().ok_or("missing key review")?;
        Ok(rows
            .iter()
            .find(|row| row["key_sha256"] == self.selection.key_sha256)
            .and_then(|row| {
                let model = &row["models"][&self.selection.model_id];
                if model["eligible"] != true || model["history_pending"] != false {
                    return None;
                }
                model["remaining"].as_i64().filter(|n| *n > 0)
            }))
    }

    pub(super) fn credentials(&self, root: &Path) -> Result<(String, PathBuf, PathBuf)> {
        let (settings, ledger) = profile_files(root)?;
        let data = settings_json(&settings)?;
        let rows = data["api_keys_with_status"]
            .as_array()
            .ok_or("missing saved keys")?;
        let mut keys = rows.iter().filter_map(|row| {
            let key = row["key"].as_str()?;
            (row["provider"] == "gemini" && key_hash(key) == self.selection.key_sha256)
                .then_some(key)
        });
        let key = keys.next().ok_or("selected key unavailable")?;
        if keys.next().is_some() {
            return Err("ambiguous selected key".into());
        }
        Ok((key.to_owned(), settings, ledger))
    }
}

fn settings_json(path: &Path) -> Result<Value> {
    if fs::metadata(path)?.len() > 8 * 1024 * 1024 {
        return Err("oversized Gemini settings".into());
    }
    let bytes = fs::read(path)?;
    if bytes.len() > 8 * 1024 * 1024 {
        return Err("oversized Gemini settings".into());
    }
    Ok(serde_json::from_slice(&bytes)?)
}
