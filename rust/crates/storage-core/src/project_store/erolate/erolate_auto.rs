//! Reviewed automatic matching: fingerprint the complete local inputs and
//! write only newly accepted, unique pairs in the existing sidecar transaction.
use super::{erolate_schema as schema, erolate_view as view};
use crate::{
    open_read_only,
    project_store::{base::query, workspace_exchange::check_workspace},
    Result,
};
use fuul_source_core::{chapter_context::sha, erolate_match::propose};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::{collections::BTreeSet, path::Path};

fn projects(conn: &Connection, owner: i64) -> Result<Vec<Value>> {
    view::account(conn, owner)?;
    view::bounded(query(
        conn,
        "SELECT id,title_ru,lifecycle_status FROM projects WHERE account_id=? ORDER BY id LIMIT 5001",
        [owner],
    )?)
}

fn pairs(conn: &Connection, link: i64) -> Result<Vec<Value>> {
    view::bounded(query(
        conn,
        "SELECT project_id,book_id,origin,matched_at FROM erolate_matches
         WHERE link_id=? ORDER BY project_id LIMIT 5001",
        [link],
    )?)
}

fn title_rows(rows: &[Value], id: &str, title: &str) -> Result<Vec<(i64, String)>> {
    rows.iter()
        .map(|row| {
            Ok((
                row[id].as_i64().ok_or("missing Erolate title identity")?,
                row[title]
                    .as_str()
                    .ok_or("missing Erolate title")?
                    .to_owned(),
            ))
        })
        .collect()
}

fn candidate_rows(projects: &[Value], books: &[Value], pairs: &[Value]) -> Result<Value> {
    let paired: BTreeSet<_> = pairs
        .iter()
        .filter_map(|row| row["project_id"].as_i64())
        .collect();
    let occupied: BTreeSet<_> = pairs
        .iter()
        .filter_map(|row| row["book_id"].as_i64())
        .collect();
    let local: Vec<_> = projects
        .iter()
        .filter(|row| !paired.contains(&row["id"].as_i64().unwrap_or(0)))
        .cloned()
        .collect();
    let remote: Vec<_> = books
        .iter()
        .filter(|row| {
            row["active"] == 1
                && row["excluded"] == 0
                && !occupied.contains(&row["book_id"].as_i64().unwrap_or(0))
        })
        .cloned()
        .collect();
    let proposals = propose(
        &title_rows(&local, "id", "title_ru")?,
        &title_rows(&remote, "book_id", "title")?,
    )?;
    Ok(json!(proposals))
}

fn plan(ledger: &Connection, main: &Connection, owner: i64, link: i64) -> Result<Value> {
    let binding = view::link(ledger, owner, link)?;
    let projects = projects(main, owner)?;
    let books = view::books(ledger, link)?;
    let pairs = pairs(ledger, link)?;
    let candidates = candidate_rows(&projects, &books, &pairs)?;
    let fingerprint = sha(&json!([
        "FUUL_EROLATE_AUTO_V1",
        owner,
        binding,
        projects,
        books,
        pairs,
        candidates
    ])
    .to_string());
    Ok(json!({
        "status":"REVIEWED","link":link,"fingerprint":fingerprint,
        "candidates":candidates,"remote_requests":0
    }))
}

pub fn preview(root: &Path, owner: i64, link: i64) -> Result<Value> {
    let root = check_workspace(root)?;
    let main = open_read_only(&root.join("projects.sqlite3"))?;
    let ledger = schema::read(&root)?.ok_or("initialize Erolate ledger first")?;
    let tx = ledger.unchecked_transaction()?;
    if !schema::ready(&tx)? {
        return Err("initialize Erolate ledger first".into());
    }
    let result = plan(&tx, &main, owner, link)?;
    tx.commit()?;
    Ok(result)
}

pub(super) fn save(
    ledger: &Connection,
    main: &Connection,
    owner: i64,
    link: i64,
    expected: &str,
) -> Result<Value> {
    let reviewed = plan(ledger, main, owner, link)?;
    let rows = reviewed["candidates"]
        .as_array()
        .ok_or("missing reviewed pairs")?;
    if reviewed["fingerprint"] != expected || rows.is_empty() {
        return Err("empty or stale Erolate automatic match approval".into());
    }
    for row in rows {
        ledger.execute(
            "INSERT INTO erolate_matches(link_id,project_id,book_id,origin) VALUES(?,?,?,'auto')",
            params![
                link,
                row["project_id"].as_i64().ok_or("invalid project")?,
                row["erolate_book_id"].as_i64().ok_or("invalid book")?
            ],
        )?;
    }
    Ok(json!({"status":"AUTO_MATCH_SAVED","count":rows.len()}))
}
