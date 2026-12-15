//! Prepared translation intake. No provider, browser or publication effects.
use super::{files, scoped, Scope};
use crate::{open_read_only, project_store::ProjectStore, Result};
use fuul_source_core::{
    book_text::convert_document,
    chapter_context::sha,
    ready_translation::{import_as_html, load_ready_files, reviewed_book_candidates},
    txt_structure::scan,
};
use rusqlite::params;
use serde_json::{json, Value};
use std::{collections::BTreeSet, fs, path::Path};

const HEADING: &str = r"^(?:глава|chapter)\s*№?\s*\d+(?:\b|[.:-])";

fn parse(path: &Path) -> Result<Vec<Value>> {
    let meta = fs::symlink_metadata(path)?;
    if !path.is_absolute()
        || !meta.is_file()
        || meta.file_type().is_symlink()
        || meta.len() == 0
        || meta.len() > 256 * 1024 * 1024
    {
        return Err("ordinary bounded translation file required".into());
    }
    let extension = path
        .extension()
        .and_then(|s| s.to_str())
        .map(str::to_ascii_lowercase)
        .ok_or("missing ready file extension")?;
    let candidates = match extension.as_str() {
        "epub" => load_ready_files(&[path.to_path_buf()])?,
        "txt" | "docx" => {
            let text = convert_document(path)?.text;
            let boundaries = scan(&text, Some(HEADING))?;
            if boundaries.is_empty() {
                load_ready_files(&[path.to_path_buf()])?
            } else {
                reviewed_book_candidates(&text, boundaries, &path.to_string_lossy(), false)?
            }
        }
        _ => return Err("choose EPUB, TXT or DOCX".into()),
    };
    if candidates.is_empty() || candidates.len() > 10_000 {
        return Err("invalid ready chapter count".into());
    }
    import_as_html(&candidates)
}

struct Prepared {
    payload: Vec<Value>,
    review: Value,
}

fn protected(store: &ProjectStore, scope: Scope, index: i64, old: &Value) -> Result<bool> {
    let linked: bool = store.conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM source_rulate_links WHERE project_id=?1
         AND project_source_id=?2 AND source_chapter_index=?3)",
        params![scope.project, scope.source, index],
        |row| row.get(0),
    )?;
    Ok(linked
        || old["rulate_chapter_id"].as_i64().unwrap_or(0) > 0
        || matches!(
            old["publish_status"].as_str(),
            Some("published" | "publishing")
        )
        || old["translation_status"] == "translating"
        || old["publish_error"]
            .as_str()
            .is_some_and(|s| s.starts_with("RULATE_CREATE_UNCERTAIN")))
}

fn classify(
    store: &ProjectStore,
    scope: Scope,
    row: &mut Value,
    old: &Value,
    replace: bool,
) -> Result<&'static str> {
    let index = row["chapter_index"]
        .as_i64()
        .ok_or("missing chapter index")?;
    if protected(store, scope, index, old)? {
        return Ok("protected");
    }
    let text = old["translated_text"].as_str().unwrap_or("");
    let html = old["translated_html"].as_str().unwrap_or("");
    if row["translated_text"] == text && !text.trim().is_empty() {
        return Ok("unchanged");
    }
    if text.trim().is_empty() && html.trim().is_empty() {
        return Ok("import");
    }
    if replace {
        row["on_conflict"] = json!("replace");
        row["expected_translation_hash"] = json!(sha(text));
        return Ok("replace");
    }
    Ok("conflict")
}

fn prepare(store: &ProjectStore, scope: Scope, path: &Path, replace: bool) -> Result<Prepared> {
    let source = scoped(store, scope)?;
    let mut seen = BTreeSet::new();
    let mut payload = Vec::new();
    let mut evidence = Vec::new();
    let mut chapters = Vec::new();
    let mut total = 0usize;
    for mut row in parse(path)? {
        let index = row["chapter_index"]
            .as_i64()
            .filter(|n| *n > 0)
            .ok_or("invalid chapter index")?;
        if !seen.insert(index) {
            return Err("duplicate chapter numbers; review source file".into());
        }
        let text = row["translated_text"]
            .as_str()
            .ok_or("missing translation")?;
        let size = text.len();
        let chars = text.chars().count();
        total = total.checked_add(size).ok_or("translation size overflow")?;
        if size > 2 * 1024 * 1024 || total > 64 * 1024 * 1024 {
            return Err("split ready translation into smaller batches".into());
        }
        let old = store.get_chapter(scope.source, index)?;
        let action = classify(store, scope, &mut row, &old, replace)?;
        chapters.push(
            json!({"index":index,"title":row["chapter_title"],"chars":chars,"action":action}),
        );
        evidence.push(json!([old, row, action]));
        if matches!(action, "import" | "replace") {
            payload.push(row);
        }
    }
    let fingerprint = sha(&serde_json::to_string(&json!([
        "FUUL_READY_IMPORT_V1",
        scope,
        source,
        replace,
        evidence
    ]))?);
    Ok(Prepared {
        review: json!({"fingerprint":fingerprint,"chapters":chapters,
            "chapter_count":seen.len(),"will_import":payload.len(),"replace":replace}),
        payload,
    })
}

pub fn preview(root: &Path, scope: Scope, path: &Path, replace: bool) -> Result<Value> {
    let root = files::check_workspace(root)?;
    let store = ProjectStore {
        conn: open_read_only(&root.join("projects.sqlite3"))?,
    };
    let tx = store.conn.unchecked_transaction()?;
    let prepared = prepare(&store, scope, path, replace)?;
    tx.commit()?;
    Ok(prepared.review)
}

pub(in crate::project_store) fn apply(
    store: &mut ProjectStore,
    scope: Scope,
    path: &Path,
    replace: bool,
    expected: &str,
) -> Result<Value> {
    let prepared = prepare(store, scope, path, replace)?;
    if prepared.review["fingerprint"] != expected || prepared.payload.is_empty() {
        return Err("ready translation review changed or contains no writes".into());
    }
    let result = store.import_prepared_chapter_translations(scope.source, &prepared.payload)?;
    Ok(json!({"status":"READY_IMPORTED","fingerprint":expected,"result":result}))
}
