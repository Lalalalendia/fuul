//! Read-only Erolate migration advertisement plans. No remote or local mutations.
use super::{erolate_ad_targets as target, erolate_schema as schema, erolate_view as view};
use crate::{
    open_read_only,
    project_store::{
        base::{one, query},
        workspace_exchange::check_workspace,
    },
    Result,
};
use fuul_source_core::{advertising::build_notice, chapter_context::sha};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

fn project_map(conn: &Connection, owner: i64) -> Result<BTreeMap<i64, Value>> {
    let rows = view::bounded(query(
        conn,
        "SELECT id,title_ru,rulate_book_id,cover_url FROM projects
         WHERE account_id=? ORDER BY id LIMIT 5001",
        [owner],
    )?)?;
    rows.into_iter()
        .map(|row| Ok((row["id"].as_i64().ok_or("invalid project identity")?, row)))
        .collect()
}

fn matched_pool(
    ledger: &Connection,
    link: i64,
    projects: &BTreeMap<i64, Value>,
) -> Result<Vec<Value>> {
    let rows = view::bounded(query(
        ledger,
        "SELECT m.project_id,m.book_id,m.origin,m.matched_at,b.title
         FROM erolate_matches m JOIN erolate_books b
         ON b.link_id=m.link_id AND b.book_id=m.book_id
         WHERE m.link_id=? AND b.active=1 AND b.excluded=0 ORDER BY m.project_id LIMIT 5001",
        [link],
    )?)?;
    let mut pool = Vec::new();
    for mut row in rows {
        if let Some(project) = row["project_id"].as_i64().and_then(|id| projects.get(&id)) {
            row["cover_url"] = project["cover_url"].clone();
            pool.push(row);
        }
    }
    Ok(pool)
}

fn task(
    ledger: &Connection,
    link: i64,
    project: &Value,
    current: &Value,
    row: &Value,
    pool: &[Value],
) -> Result<(Value, bool)> {
    let pid = project["id"].as_i64().ok_or("invalid project")?;
    let chapter = row["rulate_chapter_id"].as_i64().ok_or("invalid chapter")?;
    let url = match target::chapter_url(row) {
        Ok(url) => url,
        Err(_) => {
            return Ok((
                json!({"project_id":pid,"chapter_id":chapter,"reason":"INVALID_CHAPTER_URL"}),
                false,
            ));
        }
    };
    let book = current["book_id"].as_i64().ok_or("invalid Erolate book")?;
    let (html, ids) = build_notice(book, pool, &url)?;
    let digest = sha(&html);
    let history = target::history(ledger, pid, chapter)?;
    if let Some(reason) = target::refusal(&history, link, book, &digest) {
        return Ok((
            json!({"project_id":pid,"chapter_id":chapter,"reason":reason}),
            false,
        ));
    }
    let prior_hashes: Vec<_> = history
        .iter()
        .filter(|row| row["link_id"] == link && row["status"] == "done")
        .filter_map(|row| row["html_hash"].as_str())
        .collect();
    let revision = sha(&json!([link, project, current, row, ids, digest, history]).to_string());
    Ok((
        json!({
            "link_id":link,"project_id":pid,"project_title":project["title_ru"],
            "erolate_book_id":book,"chapter_id":chapter,"chapter_title":row["chapter_title"],
            "chapter_url":url,"is_paid":row["is_paid"],"is_delayed":row["is_delayed"],
            "html":html,"html_hash":digest,"advertised_book_ids":ids,"revision":revision,
            "prior_verified_hashes":prior_hashes
        }),
        true,
    ))
}

pub(super) fn plan(
    main: &Connection,
    ledger: &Connection,
    owner: i64,
    link: i64,
    mode: &str,
    ids: &[i64],
) -> Result<Value> {
    validate_selection(mode, ids)?;
    view::account(main, owner)?;
    let binding = view::link(ledger, owner, link)?;
    let account = one(
        main,
        "SELECT site_user_id FROM rulate_accounts WHERE id=?",
        [owner],
    )?;
    let site_user = account["site_user_id"].clone();
    let projects = project_map(main, owner)?;
    let pool = matched_pool(ledger, link, &projects)?;
    let mut tasks = Vec::new();
    let mut skipped = Vec::new();
    let mut total = 0;
    for pid in ids {
        let project = projects
            .get(pid)
            .ok_or("project outside selected Rulate account")?;
        let Some(current) = pool.iter().find(|row| row["project_id"] == *pid) else {
            skipped.push(json!({"project_id":pid,"reason":"NO_ACTIVE_MATCH"}));
            continue;
        };
        let rows = target::targets(main, *pid, mode)?;
        total += rows.len();
        if total > target::MAX_TASKS {
            return Err("select at most 32 existing Erolate chapter targets per preview".into());
        }
        if rows.is_empty() {
            skipped.push(json!({"project_id":pid,"reason":"NO_ELIGIBLE_CHAPTER"}));
        }
        for row in rows {
            let (item, ready) = task(ledger, link, project, current, &row, &pool)?;
            if ready {
                tasks.push(item);
            } else {
                skipped.push(item);
            }
        }
    }
    let fingerprint = sha(&json!([
        "FUUL_EROLATE_AD_PLAN_V2",
        owner,
        site_user,
        binding,
        mode,
        ids,
        pool,
        tasks,
        skipped
    ])
    .to_string());
    Ok(json!({
        "status":"REVIEWED","account":owner,"site_user":site_user,"link_id":link,"mode":mode,
        "pool_size":pool.len(),"tasks":tasks,"skipped":skipped,
        "fingerprint":fingerprint,"remote_requests":0,"remote_writes":0
    }))
}

/// Scope must be explicit, bounded and unique. Do not silently truncate plans.
/// The exact plan can be recomputed under the writer lease by a future executor.
fn validate_selection(mode: &str, ids: &[i64]) -> Result<()> {
    let unique: BTreeSet<_> = ids.iter().copied().collect();
    if !target::valid_mode(mode)
        || ids.is_empty()
        || ids.len() > target::MAX_TASKS
        || unique.len() != ids.len()
        || unique.iter().any(|id| *id <= 0)
    {
        return Err("invalid Erolate advertisement selection".into());
    }
    Ok(())
}

pub(in crate::project_store) fn review_scoped(
    root: &Path,
    main: &Connection,
    owner: i64,
    link: i64,
    mode: &str,
    ids: &[i64],
) -> Result<Value> {
    let ledger = schema::read(root)?.ok_or("initialize Erolate ledger first")?;
    let mt = main.unchecked_transaction()?;
    let lt = ledger.unchecked_transaction()?;
    if !schema::ready(&lt)? {
        return Err("initialize Erolate ledger first".into());
    }
    let value = plan(&mt, &lt, owner, link, mode, ids)?;
    lt.commit()?;
    mt.commit()?;
    Ok(value)
}

pub fn ad_preview(root: &Path, owner: i64, link: i64, mode: &str, ids: &[i64]) -> Result<Value> {
    validate_selection(mode, ids)?;
    let root = check_workspace(root)?;
    let main = open_read_only(&root.join("projects.sqlite3"))?;
    review_scoped(&root, &main, owner, link, mode, ids)
}
