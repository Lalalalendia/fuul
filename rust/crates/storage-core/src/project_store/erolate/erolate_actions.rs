//! Local mutations only. All writes are under the existing backed-up workspace lease.
use super::{
    erolate_auto,
    erolate_request::{CatalogBook, Request},
    erolate_schema as schema, erolate_view as view,
};
use crate::{
    project_store::base::{changed, one},
    Result,
};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::{collections::BTreeSet, path::Path};

fn consent(value: &str, expected: &str) -> Result<()> {
    if value != expected {
        return Err("explicit local Erolate consent required".into());
    }
    Ok(())
}

fn add_link(conn: &Connection, owner: i64, user: i64, login: &str) -> Result<Value> {
    let login = login.trim();
    if user <= 0 || login.len() > 256 || login.chars().any(char::is_control) {
        return Err("invalid Erolate identity".into());
    }
    conn.execute(
        "INSERT INTO erolate_links(rulate_account_id,erolate_user_id,erolate_login) VALUES(?,?,?)",
        params![owner, user, login],
    )?;
    Ok(json!({"status":"LINK_ADDED","link":conn.last_insert_rowid()}))
}

fn import_catalog(
    conn: &Connection,
    id: i64,
    expected: &str,
    rows: &[CatalogBook],
) -> Result<Value> {
    let previous = view::books(conn, id)?;
    if view::catalog_revision(id, &previous) != expected {
        return Err("stale Erolate catalog".into());
    }
    write_catalog(conn, id, rows, true)?;
    // A manually imported snapshot is not a verified live synchronization.
    Ok(json!({"status":"LOCAL_CATALOG_IMPORTED","count":rows.len()}))
}

pub(super) fn write_catalog(
    conn: &Connection,
    id: i64,
    rows: &[CatalogBook],
    complete: bool,
) -> Result<()> {
    if rows.is_empty() || rows.len() > 5000 {
        return Err("empty or oversized Erolate catalog".into());
    }
    let mut ids = BTreeSet::new();
    for row in rows {
        if row.book_id <= 0
            || !ids.insert(row.book_id)
            || row.title.trim().is_empty()
            || row.title.len() > 1024
            || row.title.chars().any(char::is_control)
        {
            return Err("invalid or duplicate Erolate catalog entry".into());
        }
    }
    if complete {
        conn.execute("UPDATE erolate_books SET active=0 WHERE link_id=?", [id])?;
    }
    for row in rows {
        conn.execute(
            "INSERT INTO erolate_books(link_id,book_id,title,active) VALUES(?,?,?,1)
             ON CONFLICT(link_id,book_id) DO UPDATE SET title=excluded.title,active=1",
            params![id, row.book_id, row.title.trim()],
        )?;
    }
    // Do not create a catalog that exceeds the existing bounded read contract.
    view::books(conn, id)?;
    Ok(())
}

fn exclude(conn: &Connection, id: i64, book: i64, expected: bool, excluded: bool) -> Result<Value> {
    if book <= 0 || expected == excluded {
        return Err("invalid Erolate exclusion transition".into());
    }
    changed(
        conn.execute(
            "UPDATE erolate_books SET excluded=?1 WHERE link_id=?2 AND book_id=?3 AND excluded=?4",
            params![i64::from(excluded), id, book, i64::from(expected)],
        )?,
        "Erolate catalog entry changed or missing",
    )?;
    Ok(json!({"status":"EXCLUSION_SAVED","book":book}))
}

fn project(conn: &Connection, owner: i64, id: i64) -> Result<()> {
    if id <= 0
        || one(
            conn,
            "SELECT id FROM projects WHERE id=?1 AND account_id=?2",
            params![id, owner],
        )?
        .is_null()
    {
        return Err("project outside selected Rulate account".into());
    }
    Ok(())
}

fn matching(
    conn: &Connection,
    link: i64,
    project: i64,
    book: Option<i64>,
    expected: Option<i64>,
) -> Result<Value> {
    let previous = one(
        conn,
        "SELECT book_id FROM erolate_matches WHERE link_id=?1 AND project_id=?2",
        params![link, project],
    )?;
    if previous["book_id"].as_i64() != expected || book == expected {
        return Err("Erolate match changed since review".into());
    }
    if let Some(book) = book {
        if book <= 0 || one(
            conn,
            "SELECT book_id FROM erolate_books WHERE link_id=?1 AND book_id=?2 AND active=1 AND excluded=0",
            params![link, book],
        )?.is_null() {
            return Err("Erolate book inactive, excluded or missing".into());
        }
        conn.execute(
            "INSERT INTO erolate_matches(link_id,project_id,book_id,origin) VALUES(?,?,?,'manual')
             ON CONFLICT(link_id,project_id) DO UPDATE SET book_id=excluded.book_id,
                origin='manual',matched_at=CURRENT_TIMESTAMP",
            params![link, project, book],
        )?;
    } else {
        changed(
            conn.execute(
                "DELETE FROM erolate_matches WHERE link_id=?1 AND project_id=?2",
                params![link, project],
            )?,
            "Erolate match missing",
        )?;
    }
    // Existing receipts remain historical evidence even after remapping.
    Ok(json!({"status":"MATCH_SAVED","project":project,"book":book}))
}

fn catalog_command(ledger: &Connection, owner: i64, request: Request) -> Result<Value> {
    let result = match request {
        Request::AddLink {
            user_id,
            login,
            consent: value,
        } => {
            consent(&value, "SAVE_LOCAL_EROLATE_STATE")?;
            add_link(ledger, owner, user_id, &login)?
        }
        Request::ImportCatalog {
            link,
            expected,
            books,
            consent: value,
        } => {
            consent(&value, "IMPORT_REVIEWED_EROLATE_CATALOG")?;
            view::link(ledger, owner, link)?;
            import_catalog(ledger, link, &expected, &books)?
        }
        Request::Exclude {
            link,
            book,
            expected,
            excluded,
            consent: value,
        } => {
            consent(&value, "SAVE_LOCAL_EROLATE_STATE")?;
            view::link(ledger, owner, link)?;
            exclude(ledger, link, book, expected, excluded)?
        }
        _ => return Err("unsupported Erolate catalog mutation".into()),
    };
    Ok(result)
}

fn match_command(
    ledger: &Connection,
    projects: &Connection,
    owner: i64,
    request: Request,
) -> Result<Value> {
    let result = match request {
        Request::Match {
            link,
            project: id,
            book,
            expected,
            consent: value,
        } => {
            consent(&value, "SAVE_LOCAL_EROLATE_STATE")?;
            view::link(ledger, owner, link)?;
            project(projects, owner, id)?;
            matching(ledger, link, id, Some(book), expected)?
        }
        Request::Unmatch {
            link,
            project: id,
            expected,
            consent: value,
        } => {
            consent(&value, "SAVE_LOCAL_EROLATE_STATE")?;
            view::link(ledger, owner, link)?;
            project(projects, owner, id)?;
            matching(ledger, link, id, None, Some(expected))?
        }
        Request::AutoSave {
            link,
            expected,
            consent: value,
        } => {
            consent(&value, "SAVE_REVIEWED_EROLATE_AUTO_MATCHES")?;
            erolate_auto::save(ledger, projects, owner, link, &expected)?
        }
        _ => return Err("unsupported Erolate matching mutation".into()),
    };
    Ok(result)
}

pub(in crate::project_store) fn apply(
    root: &Path,
    projects: &Connection,
    owner: i64,
    request: Request,
) -> Result<Value> {
    view::account(projects, owner)?;
    if let Request::Initialize { consent: value } = &request {
        consent(value, "INITIALIZE_EROLATE_LEDGER")?;
        schema::initialize(root, projects)?;
        return Ok(json!({"status":"READY","remote_requests":0}));
    }
    let mut conn = schema::writable(root, false)?;
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    if !schema::ready(&tx)? {
        return Err("Erolate migration requires explicit initialization".into());
    }
    let mut result = match request {
        Request::AddLink { .. } | Request::ImportCatalog { .. } | Request::Exclude { .. } => {
            catalog_command(&tx, owner, request)?
        }
        _ => match_command(&tx, projects, owner, request)?,
    };
    tx.commit()?;
    result["remote_requests"] = json!(0);
    Ok(result)
}
