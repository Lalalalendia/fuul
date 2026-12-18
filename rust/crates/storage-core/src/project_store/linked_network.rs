//! Query-only access to the existing related-books ledger. Never creates a database.
#[path = "linked_network/plan.rs"]
mod plan;
use super::base::{one, query};
use crate::{open_read_only, Result};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::{collections::BTreeMap, path::Path};

const MAX_BOOKS: usize = 5_000;

fn sidecar(db: &Path, name: &str) -> Result<Option<Connection>> {
    let path = db.parent().ok_or("missing profile directory")?.join(name);
    match std::fs::symlink_metadata(&path) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => {
            if path.canonicalize()? != path {
                return Err("redirected network sidecar".into());
            }
            Ok(Some(open_read_only(&path)?))
        }
        Ok(_) => Err("invalid network sidecar".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

fn table(conn: &Connection, name: &str) -> Result<bool> {
    Ok(conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name=?1)",
        [name],
        |r| r.get(0),
    )?)
}

fn bounded(rows: Vec<Value>) -> Result<Vec<Value>> {
    if rows.len() > MAX_BOOKS {
        return Err("local network scope exceeds 5000 books".into());
    }
    Ok(rows)
}

pub fn scopes(db: &Path) -> Result<Value> {
    let conn = open_read_only(db)?;
    let accounts = bounded(query(
        &conn,
        "SELECT id AS scope,login AS label FROM rulate_accounts
         WHERE id>0 AND site_user_id>0 ORDER BY login COLLATE NOCASE LIMIT 5001",
        [],
    )?)?;
    let mut scopes = Vec::new();
    let mut labels = BTreeMap::new();
    for mut row in accounts {
        let id = row["scope"].as_i64().ok_or("invalid account")?;
        labels.insert(id, row["label"].as_str().unwrap_or("").to_owned());
        row["site"] = json!("rulate");
        scopes.push(row);
    }
    if let Some(erolate) = sidecar(db, "erolate.sqlite3")? {
        for row in bounded(query(
            &erolate,
            "SELECT id,rulate_account_id,erolate_user_id FROM erolate_links
             WHERE id>0 AND erolate_user_id>0 ORDER BY id LIMIT 5001",
            [],
        )?)? {
            let owner = row["rulate_account_id"].as_i64().unwrap_or(0);
            if let Some(label) = labels.get(&owner) {
                scopes.push(json!({"site":"erolate","scope":row["id"],
                    "label":format!("{label} / Erolate #{}",row["erolate_user_id"])}));
            }
        }
    }
    Ok(json!({"scopes":scopes,"remote_requests":0}))
}

fn rulate_books(conn: &Connection, scope: i64) -> Result<Vec<Value>> {
    if one(
        conn,
        "SELECT id FROM rulate_accounts WHERE id=?1 AND site_user_id>0",
        [scope],
    )?
    .is_null()
    {
        return Err("unknown Rulate account".into());
    }
    bounded(query(
        conn,
        "SELECT rulate_book_id AS book_id,title_ru AS title FROM projects
         WHERE account_id=?1 AND rulate_book_id>0 ORDER BY rulate_book_id LIMIT 5001",
        [scope],
    )?)
}

fn erolate_books(db: &Path, conn: &Connection, scope: i64) -> Result<Vec<Value>> {
    let ledger = sidecar(db, "erolate.sqlite3")?.ok_or("Erolate catalog not initialized")?;
    let link = one(
        &ledger,
        "SELECT rulate_account_id FROM erolate_links WHERE id=?1 AND erolate_user_id>0",
        [scope],
    )?;
    let owner = link["rulate_account_id"]
        .as_i64()
        .ok_or("unknown Erolate scope")?;
    if one(conn, "SELECT id FROM rulate_accounts WHERE id=?1", [owner])?.is_null() {
        return Err("Erolate account binding missing".into());
    }
    bounded(query(
        &ledger,
        "SELECT book_id,title FROM erolate_books WHERE link_id=?1 AND active=1
         AND excluded=0 AND book_id>0 ORDER BY book_id LIMIT 5001",
        [scope],
    )?)
}

fn observed(conn: &Connection, site: &str, scope: i64) -> Result<BTreeMap<i64, Value>> {
    let mut snapshots = BTreeMap::new();
    if !table(conn, "connected_network_snapshot")? {
        return Ok(snapshots);
    }
    for mut row in bounded(query(
        conn,
        "SELECT source_book_id,target_ids,checked_at FROM connected_network_snapshot
         WHERE site=?1 AND scope_id=?2 ORDER BY source_book_id LIMIT 5001",
        params![site, scope],
    )?)? {
        let source = row["source_book_id"]
            .as_i64()
            .ok_or("invalid snapshot source")?;
        let ids: Vec<i64> =
            serde_json::from_str(row["target_ids"].as_str().ok_or("invalid snapshot")?)?;
        if ids.len() > 10_000
            || ids
                .iter()
                .any(|id| *id == 0 || *id == source || *id == i64::MIN)
        {
            return Err("invalid saved network snapshot".into());
        }
        row["target_ids"] = json!(ids);
        snapshots.insert(source, row);
    }
    Ok(snapshots)
}

fn groups(conn: &Connection, site: &str, scope: i64) -> Result<Vec<Value>> {
    if !table(conn, "connected_network_groups")? {
        return Ok(Vec::new());
    }
    let mut rows = bounded(query(
        conn,
        "SELECT group_key,name,member_ids,status,scan_completed_at FROM connected_network_groups
         WHERE site=?1 AND scope_id=?2 ORDER BY updated_at DESC LIMIT 5001",
        params![site, scope],
    )?)?;
    for row in &mut rows {
        let ids: Vec<i64> =
            serde_json::from_str(row["member_ids"].as_str().ok_or("invalid group")?)?;
        if ids.len() > MAX_BOOKS || ids.iter().any(|id| *id <= 0) {
            return Err("invalid saved group members".into());
        }
        row["member_ids"] = json!(ids);
    }
    Ok(rows)
}

pub fn catalog(db: &Path, site: &str, scope: i64) -> Result<Value> {
    if scope <= 0 {
        return Err("invalid network scope".into());
    }
    let conn = open_read_only(db)?;
    let mut books = match site {
        "rulate" => rulate_books(&conn, scope)?,
        "erolate" => erolate_books(db, &conn, scope)?,
        _ => return Err("unsupported network site".into()),
    };
    let side = sidecar(db, "connected_network.sqlite3")?;
    let ledger = side.as_ref().unwrap_or(&conn);
    let tx = ledger.unchecked_transaction()?;
    let snapshots = observed(&tx, site, scope)?;
    let groups = groups(&tx, site, scope)?;
    tx.commit()?;
    for row in &mut books {
        let id = row["book_id"].as_i64().ok_or("invalid book")?;
        let snapshot = snapshots.get(&id);
        row["observed"] = snapshot
            .map(|r| r["target_ids"].clone())
            .unwrap_or(Value::Null);
        row["checked_at"] = snapshot
            .map(|r| r["checked_at"].clone())
            .unwrap_or(Value::Null);
    }
    Ok(
        json!({"site":site,"scope":scope,"books":books,"groups":groups,
        "sidecar_present":side.is_some(),"remote_requests":0}),
    )
}

/// Resolve the browser owner and the expected identity on the selected site.
pub fn browser_binding(db: &Path, site: &str, scope: i64) -> Result<(i64, i64)> {
    if scope <= 0 {
        return Err("invalid network scope".into());
    }
    let conn = open_read_only(db)?;
    let owner = match site {
        "rulate" => scope,
        "erolate" => {
            let ledger = sidecar(db, "erolate.sqlite3")?.ok_or("missing Erolate catalog")?;
            let link = one(
                &ledger,
                "SELECT rulate_account_id FROM erolate_links WHERE id=?1 AND erolate_user_id>0",
                [scope],
            )?;
            link["rulate_account_id"]
                .as_i64()
                .ok_or("unknown Erolate scope")?
        }
        _ => return Err("unsupported network site".into()),
    };
    let account = one(
        &conn,
        "SELECT site_user_id FROM rulate_accounts WHERE id=?1 AND site_user_id>0",
        [owner],
    )?;
    let rulate_user = account["site_user_id"]
        .as_i64()
        .ok_or("unknown Rulate owner")?;
    let user = if site == "rulate" {
        rulate_user
    } else {
        let ledger = sidecar(db, "erolate.sqlite3")?.ok_or("missing Erolate catalog")?;
        let link = one(
            &ledger,
            "SELECT erolate_user_id FROM erolate_links WHERE id=?1 AND rulate_account_id=?2",
            params![scope, owner],
        )?;
        link["erolate_user_id"]
            .as_i64()
            .ok_or("Erolate scope changed")?
    };
    if owner <= 0 || user <= 0 {
        return Err("invalid network browser binding".into());
    }
    Ok((owner, user))
}

/// Build a new estimate from an entire fresh, account-bound browser observation.
/// No snapshot or group is written; a partial scan cannot become a verified plan.
pub fn preview_observed(
    db: &Path,
    site: &str,
    scope: i64,
    observations: &BTreeMap<i64, Vec<i64>>,
    checked_at: &str,
) -> Result<Value> {
    if observations.len() < 2 || observations.len() > 1000 {
        return Err("incomplete or oversized network scan".into());
    }
    let mut catalog = catalog(db, site, scope)?;
    let books = catalog["books"].as_array_mut().ok_or("missing catalog")?;
    let selected: Vec<_> = observations.keys().copied().collect();
    for row in books.iter_mut() {
        let source = row["book_id"].as_i64().ok_or("invalid book")?;
        if let Some(targets) = observations.get(&source) {
            if targets.len() > 10_000
                || targets
                    .iter()
                    .any(|&id| id == 0 || id == source || id == i64::MIN)
            {
                return Err("invalid browser rows".into());
            }
            row["observed"] = json!(targets);
            row["checked_at"] = json!(checked_at);
        }
    }
    let mut result = plan::preview(books, Some(selected))?;
    if result["unknown"] != 0 {
        return Err("incomplete network observation".into());
    }
    result["mode"] = json!("LIVE_OBSERVATION");
    result["site"] = json!(site);
    result["scope"] = json!(scope);
    result["verified"] = json!(observations.len());
    result["remote_writes"] = json!(0);
    result
        .as_object_mut()
        .ok_or("invalid network plan")?
        .remove("remote_requests");
    Ok(result)
}

pub fn preview(db: &Path, site: &str, scope: i64, selected: Option<Vec<i64>>) -> Result<Value> {
    let catalog = catalog(db, site, scope)?;
    let rows = catalog["books"].as_array().ok_or("missing catalog")?;
    let mut plan = plan::preview(rows, selected)?;
    plan["site"] = json!(site);
    plan["scope"] = json!(scope);
    Ok(plan)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ledger_preserves_physical_duplicates_and_scopes() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE connected_network_snapshot(site TEXT,scope_id INTEGER,
             source_book_id INTEGER,target_ids TEXT,checked_at TEXT);
             INSERT INTO connected_network_snapshot VALUES
             ('rulate',1,11,'[12,12,99,-12,-11]','old'),('rulate',2,11,'[44]','other'),
             ('erolate',1,11,'[55]','other');",
        )
        .unwrap();
        let data = observed(&conn, "rulate", 1).unwrap();
        assert_eq!(data.len(), 1);
        assert_eq!(data[&11]["target_ids"], json!([12, 12, 99, -12, -11]));
    }
}
