//! Scoped original ZIP/DOCX exchange on an isolated ordinary workspace.
pub mod book_rescue;
mod files;
pub mod public_source;
pub mod ready;

use super::base::ProjectStore;
use crate::{open_read_only, Result};
use fuul_source_core::{chapter_context::sha, chapter_exchange as exchange};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::Path;

pub use files::check_workspace;
pub(super) use files::check_workspace_with_writer;

#[derive(Clone, Copy, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Scope {
    pub account: i64,
    pub project: i64,
    pub source: i64,
}

fn scoped(store: &ProjectStore, scope: Scope) -> Result<Value> {
    let source = store.get_source(scope.source)?;
    let project = store.get_project(scope.project)?;
    if scope.account <= 0
        || scope.project <= 0
        || scope.source <= 0
        || source["project_id"] != scope.project
        || project["account_id"] != scope.account
    {
        return Err("chapter exchange is outside selected account/project/source".into());
    }
    Ok(source)
}

struct Prepared {
    plan: Value,
    review: Value,
}

fn prepare(store: &ProjectStore, scope: Scope, path: &Path, now: &str) -> Result<Prepared> {
    let source = scoped(store, scope)?;
    let docx = files::input_format(path)?;
    let rows = store.list_chapters(scope.source)?;
    let plan = if docx {
        exchange::plan_docx(path, &source, &rows, now)?
    } else {
        exchange::plan_zip(path, &source, now)?
    };
    let indexes = plan["chapter_indexes"]
        .as_array()
        .filter(|items| !items.is_empty() && items.len() <= 100_000)
        .ok_or("invalid exchange chapter list")?;
    let selected = indexes
        .iter()
        .filter_map(Value::as_i64)
        .collect::<std::collections::BTreeSet<_>>();
    let existing: Vec<_> = rows
        .iter()
        .filter(|row| selected.contains(&row["chapter_index"].as_i64().unwrap_or(0)))
        .collect();
    if existing.iter().any(|row| {
        row["publish_status"] == "publishing"
            || row["translation_status"] == "translating"
            || row["publish_error"]
                .as_str()
                .is_some_and(|s| s.starts_with("RULATE_CREATE_UNCERTAIN"))
    }) {
        return Err("resolve interrupted publication/translation before reimport".into());
    }
    let fingerprint = sha(&serde_json::to_string(&json!([
        "FUUL_WORKSPACE_EXCHANGE_V1",
        scope,
        source,
        existing,
        plan
    ]))?);
    let review = json!({
        "fingerprint":fingerprint,"kind":plan["kind"],"same_source":plan["same_source"],
        "chapter_count":indexes.len(),"chapter_indexes":indexes,
        "existing":existing.len(),"new":indexes.len().saturating_sub(existing.len())
    });
    Ok(Prepared { plan, review })
}

pub fn preview(root: &Path, scope: Scope, path: &Path, now: &str) -> Result<Value> {
    let root = files::check_workspace(root)?;
    let store = ProjectStore {
        conn: open_read_only(&root.join("projects.sqlite3"))?,
    };
    let tx = store.conn.unchecked_transaction()?;
    let prepared = prepare(&store, scope, path, now)?;
    tx.commit()?;
    Ok(prepared.review)
}

/// Reparse and compare the exact plan while the cooperative writer lease is
/// held, then commit the already inspected payload through the original codec.
pub(super) fn apply(
    store: &mut ProjectStore,
    scope: Scope,
    path: &Path,
    now: &str,
    expected: &str,
    allow_other: bool,
) -> Result<Value> {
    let prepared = prepare(store, scope, path, now)?;
    if prepared.review["fingerprint"] != expected
        || (prepared.review["same_source"] != true && !allow_other)
    {
        return Err("exchange review changed or foreign source not approved".into());
    }
    let rows = prepared.plan["payload"]
        .as_array()
        .ok_or("missing exchange payload")?;
    let result = match prepared.plan["kind"].as_str() {
        Some("source") => store.import_source_snapshots(scope.source, rows)?,
        Some("translation") => store.import_translation_snapshots(scope.source, rows)?,
        _ => return Err("unsupported exchange kind".into()),
    };
    Ok(json!({"status":"IMPORTED","fingerprint":expected,"result":result}))
}

pub fn export(root: &Path, scope: Scope, requested: &Path, kind: &str, now: &str) -> Result<Value> {
    let root = files::check_workspace(root).map_err(|e| format!("workspace validation: {e}"))?;
    let store = ProjectStore {
        conn: open_read_only(&root.join("projects.sqlite3"))
            .map_err(|e| format!("read-only database: {e}"))?,
    };
    let tx = store.conn.unchecked_transaction()?;
    scoped(&store, scope).map_err(|e| format!("source ownership: {e}"))?;
    let target =
        files::destination(&root, requested).map_err(|e| format!("export destination: {e}"))?;
    let stage = files::Stage::new(&target).map_err(|e| format!("export staging: {e}"))?;
    let result = store
        .export_chapters(scope.source, &stage.path, kind, stage.docx, now)
        .map_err(|e| format!("archive creation: {e}"))?;
    tx.commit()
        .map_err(|e| format!("read snapshot completion: {e}"))?;
    stage
        .publish(&target)
        .map_err(|e| format!("no-clobber archive publication: {e}"))?;
    Ok(json!({"status":"EXPORTED","kind":kind,"result":result}))
}
