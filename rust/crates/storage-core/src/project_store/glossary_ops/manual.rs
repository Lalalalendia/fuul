//! Manual glossary changes use an explicit replay journal; SQLite and JSON
//! cannot be committed atomically together. All callers hold the fixture lease.
mod patch;

use super::{
    card_view::{self, pending, JOURNAL},
    mirror::{self, rows},
};
use crate::{settings_io, Result};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::{fs, path::Path};
const MAX_BYTES: usize = 16 * 1024 * 1024;

fn scoped(conn: &Connection, account: i64, project: i64) -> Result<()> {
    let valid: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM projects WHERE id=?1 AND account_id=?2)",
        params![project, account],
        |row| row.get(0),
    )?;
    if account < 0 || project <= 0 || !valid {
        return Err("manual glossary outside account scope".into());
    }
    Ok(())
}

fn apply_sql(
    conn: &mut Connection,
    account: i64,
    project: i64,
    target: &[Value],
    before: &Value,
) -> Result<()> {
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    scoped(&tx, account, project)?;
    let current = mirror::signature(&rows(&tx, project)?);
    let intended = mirror::signature(target);
    if json!(current) != *before && current != intended {
        return Err("manual glossary recovery SQLite changed independently".into());
    }
    if current != intended {
        mirror::replace(&tx, project, &intended)?;
    }
    tx.commit()?;
    Ok(())
}

fn apply(conn: &mut Connection, root: &Path, journal: &Value) -> Result<()> {
    let account = journal["account"].as_i64().ok_or("missing account")?;
    let project = journal["project"].as_i64().ok_or("missing project")?;
    let bytes = journal["target_json"]
        .as_str()
        .ok_or("missing target JSON")?
        .as_bytes();
    if bytes.len() > MAX_BYTES {
        return Err("manual glossary exceeds file budget".into());
    }
    let target: Vec<Value> = serde_json::from_slice(bytes)?;
    mirror::normalized(&target)?;
    let file = card_view::read_file(root, project)?;
    let current_file = json!(file.hash);
    let next_file = json!(card_view::digest(bytes));
    if current_file != journal["before_file"] && current_file != next_file {
        return Err("manual glossary recovery file changed independently".into());
    }

    apply_sql(conn, account, project, &target, &journal["before_sql"])?;
    // Only the two accepted endpoints may be advanced. Keep the journal on
    // any failure so startup recovery can retry from the committed endpoint.
    if current_file != next_file {
        let folder = card_view::folder(root, project, true)?.ok_or("missing glossary directory")?;
        settings_io::write_bytes(&folder.join("project_glossary.json"), bytes)?;
    }
    if card_view::read_file(root, project)?.hash != Some(card_view::digest(bytes)) {
        return Err("manual glossary file readback mismatch".into());
    }
    fs::remove_file(root.join(JOURNAL))?;
    Ok(())
}

pub(super) fn recover(conn: &mut Connection, root: &Path) -> Result<()> {
    if !pending(root)? {
        return Ok(());
    }
    let path = root.join(JOURNAL);
    if path.canonicalize()? != path || fs::metadata(&path)?.len() > (MAX_BYTES as u64 * 3) {
        return Err("invalid manual glossary recovery journal".into());
    }
    let journal: Value = serde_json::from_slice(&fs::read(path)?)?;
    if journal["version"] != 1
        || journal.get("before_sql").is_none()
        || journal.get("before_file").is_none()
    {
        return Err("invalid manual glossary recovery journal".into());
    }
    apply(conn, root, &journal)
}

pub(super) fn save_manual(
    conn: &mut Connection,
    root: &Path,
    account: i64,
    project: i64,
    expected: &str,
    changes: &[Value],
) -> Result<()> {
    if pending(root)? {
        return Err("manual glossary recovery required before another write".into());
    }
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    scoped(&tx, account, project)?;
    let stored = rows(&tx, project)?;
    let file = card_view::read_file(root, project)?;
    if !card_view::compatible(&stored, &file)
        || card_view::revision(project, &stored, &file)? != expected
    {
        return Err("manual glossary changed or mirrors disagree".into());
    }
    let base = if file.rows.is_empty() {
        &stored
    } else {
        &file.rows
    };
    let target = patch::apply(base, changes)?;
    let target_json = serde_json::to_string_pretty(&target)?;
    if target_json.len() > MAX_BYTES {
        return Err("manual glossary exceeds file budget".into());
    }
    let journal = json!({
        "version":1,"account":account,"project":project,
        "before_sql":mirror::signature(&stored),"before_file":file.hash,"target_json":target_json
    });
    let bytes = serde_json::to_vec_pretty(&journal)?;
    if bytes.len() > MAX_BYTES * 3 {
        return Err("manual glossary exceeds recovery budget".into());
    }
    // No DB/file mutation until the durable replay intent is installed.
    settings_io::write_bytes(&root.join(JOURNAL), &bytes)?;
    tx.commit()?;
    apply(conn, root, &journal)
}
