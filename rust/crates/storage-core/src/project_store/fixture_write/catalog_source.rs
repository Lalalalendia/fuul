//! Local TOC attachment for an explicitly linked China Manager original.
#[path = "catalog_source/toc.rs"]
mod toc;
use super::{
    catalog_selection::{backup, check_queue, external_path},
    session::FixtureWriteSession,
};
use crate::{
    project_store::{base::one, catalog_ops, source_url_identity},
    Result,
};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::path::Path;
use toc::Toc;

fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}

fn link(conn: &Connection, selected: &Value) -> Result<Value> {
    let project = selected["project_id"].as_i64().ok_or("missing project")?;
    let row = one(
        conn,
        "SELECT l.*,p.account_id,p.rulate_book_id FROM book_catalog_links l
         JOIN projects p ON p.id=l.project_id WHERE l.project_id=?1",
        [project],
    )?;
    if project <= 0
        || !matches!(field(&row, "catalog_kind"), "standalone" | "external")
        || row["account_id"].as_i64().unwrap_or(0) <= 0
    {
        return Err("explicit external original binding required".into());
    }
    let expected = json!([
        selected["catalog"],
        selected["catalog_db_path"],
        selected["china_book_id"],
        selected["catalog_created_at"],
        selected["catalog_cn_title"],
        selected["rulate_id"]
    ]);
    let actual = json!([
        row["catalog_kind"],
        row["catalog_path"],
        row["catalog_book_id"],
        row["catalog_created_at"],
        row["catalog_cn_title"],
        row["rulate_book_id"]
    ]);
    if actual != expected {
        return Err("catalog mapping changed".into());
    }
    Ok(row)
}

fn read(root: &Path, input: &Value, mapping: &Value) -> Result<Toc> {
    let external = external_path(input)?;
    let snapshot = catalog_ops::portfolio(root, external)?;
    let selected = &input["selection"];
    let keys = [
        "key",
        "project_id",
        "china_book_id",
        "catalog",
        "catalog_db_path",
        "catalog_created_at",
        "catalog_cn_title",
        "rulate_id",
    ];
    if !snapshot["books"].as_array().is_some_and(|rows| {
        rows.iter()
            .any(|r| keys.iter().all(|k| r[*k] == selected[*k]))
    }) {
        return Err("catalog identity no longer matches project".into());
    }
    let book = mapping["catalog_book_id"]
        .as_i64()
        .ok_or("missing catalog book")?;
    let details =
        catalog_ops::details(root, book, field(mapping, "catalog_kind"), external, 20_001)?
            .ok_or("catalog book missing")?;
    if details["created_at"] != mapping["catalog_created_at"]
        || field(&details, "cn_title") != field(mapping, "catalog_cn_title")
    {
        return Err("catalog book identity changed".into());
    }
    toc::parse(&details, field(input, "source_url"))
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Change {
    New,
    Existing(i64, bool),
}

fn review(conn: &Connection, mapping: &Value, toc: &Toc) -> Result<Change> {
    let rows = crate::project_store::base::query(conn,
        "SELECT ps.id,ps.source_url,ps.source_book_id,ps.toc_count,l.catalog_kind,l.catalog_path,
         l.catalog_book_id,l.catalog_created_at,l.catalog_cn_title,l.toc_anchor_count,l.toc_anchor_hash
         FROM project_sources ps LEFT JOIN project_source_catalog_links l ON l.project_source_id=ps.id
         WHERE ps.project_id=?1", [mapping["project_id"].as_i64().ok_or("missing project")?])?;
    if rows.is_empty() {
        return Ok(Change::New);
    }
    let row = &rows[0];
    let keys = [
        "catalog_kind",
        "catalog_path",
        "catalog_book_id",
        "catalog_created_at",
        "catalog_cn_title",
    ];
    if rows.len() != 1
        || keys.iter().any(|k| row[*k] != mapping[*k])
        || row["source_book_id"] != mapping["catalog_book_id"]
        || source_url_identity(field(row, "source_url"))? != source_url_identity(&toc.url)?
    {
        return Err("existing source must not be mixed or reassigned".into());
    }
    let anchor = row["toc_anchor_count"]
        .as_u64()
        .ok_or("missing TOC anchor")? as usize;
    toc::verify(toc, anchor, field(row, "toc_anchor_hash"))?;
    if row["toc_count"].as_u64() != Some(anchor as u64) {
        return Err("source count conflicts with anchor".into());
    }
    let source = row["id"].as_i64().ok_or("missing source")?;
    let local = toc::local_count(conn, source, toc)?;
    Ok(Change::Existing(
        source,
        anchor != toc.entries.len() || local != toc.entries.len(),
    ))
}

fn apply(conn: &Connection, mapping: &Value, toc: &Toc, change: Change) -> Result<usize> {
    if review(conn, mapping, toc)? != change {
        return Err("source changed during review".into());
    }
    let source = match change {
        Change::New => {
            conn.execute(
                "INSERT INTO project_sources(project_id,source_book_id,source_url,domain,
                 external_book_id,toc_count,is_primary,auto_check) VALUES(?1,?2,?3,?4,?5,0,1,0)",
                params![
                    mapping["project_id"].as_i64(),
                    mapping["catalog_book_id"].as_i64(),
                    toc.url,
                    toc.domain,
                    toc.external
                ],
            )?;
            let source = conn.last_insert_rowid();
            conn.execute(
                "INSERT INTO project_source_catalog_links(project_source_id,catalog_kind,catalog_path,
                 catalog_book_id,catalog_created_at,catalog_cn_title,toc_anchor_count,toc_anchor_hash)
                 VALUES(?1,?2,?3,?4,?5,?6,?7,?8)",
                params![source,field(mapping,"catalog_kind"),field(mapping,"catalog_path"),
                    mapping["catalog_book_id"].as_i64(),field(mapping,"catalog_created_at"),
                    field(mapping,"catalog_cn_title"),toc.entries.len() as i64,toc::hash(&toc.entries)?],
            )?;
            source
        }
        Change::Existing(source, _) => source,
    };
    let added = toc::append(conn, source, toc)?;
    conn.execute(
        "UPDATE project_source_catalog_links SET toc_anchor_count=?1,toc_anchor_hash=?2
         WHERE project_source_id=?3",
        params![toc.entries.len() as i64, toc::hash(&toc.entries)?, source],
    )?;
    conn.execute(
        "UPDATE project_sources SET toc_count=?1,updated_at=CURRENT_TIMESTAMP WHERE id=?2",
        params![toc.entries.len() as i64, source],
    )?;
    Ok(added)
}

impl FixtureWriteSession {
    pub fn attach_catalog_toc(&mut self, input: &Value) -> Result<Value> {
        if !self.writes_available() || input["consent"] != "ATTACH_EXTERNAL_CATALOG_TOC" {
            return Err("catalog TOC write not admitted".into());
        }
        let mapping = link(&self.store.conn, &input["selection"])?;
        let toc = read(&self.root, input, &mapping)?;
        let change = review(&self.store.conn, &mapping, &toc)?;
        if let Change::Existing(_, false) = change {
            return Ok(
                json!({"saved":true,"changed":0,"account":mapping["account_id"],
                "toc_count":toc.entries.len()}),
            );
        }
        check_queue(&self.store.conn, &self.root)?;
        let backup_path = backup(&self.root)?;
        if mapping != link(&self.store.conn, &input["selection"])?
            || toc != read(&self.root, input, &mapping)?
        {
            return Err("catalog changed during backup".into());
        }
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let added = apply(&tx, &mapping, &toc, change)?;
        tx.commit()?;
        Ok(
            json!({"saved":true,"changed":added,"account":mapping["account_id"],
            "toc_count":toc.entries.len(),"backup":backup_path}),
        )
    }
}
