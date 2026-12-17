//! Additive migration of historical Python ProjectStore schemas in place.
//! All DDL is derived from the frozen Python contract, not user SQL.
//! Never invent identity/ownership, drop data, or copy the book library.
use crate::{snapshot, workspace_profile, Result};
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior};
use serde::Deserialize;
use std::{collections::BTreeSet, path::Path, time::Duration};

#[derive(Deserialize)]
struct Object {
    kind: String,
    name: String,
    sql: String,
}

#[derive(Deserialize)]
struct Addition {
    table: String,
    name: String,
    definition: String,
}

impl Addition {
    fn sql(&self) -> String {
        format!(
            "ALTER TABLE {} ADD COLUMN {} {}",
            self.table, self.name, self.definition
        )
    }
}

#[derive(Deserialize)]
struct Catalog {
    tables: Vec<Object>,
    columns: Vec<Addition>,
    objects: Vec<Object>,
    edited_backfill: String,
    summary_backfill: String,
}

fn columns(conn: &Connection, table: &str) -> Result<BTreeSet<String>> {
    let mut statement = conn.prepare("SELECT lower(name) FROM pragma_table_info(?1)")?;
    let rows = statement.query_map([table], |row| row.get::<_, String>(0))?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

fn object_exists(conn: &Connection, object: &Object) -> Result<bool> {
    let kind: Option<String> = conn
        .query_row(
            "SELECT type FROM sqlite_schema WHERE name=?1 COLLATE NOCASE",
            [&object.name],
            |row| row.get(0),
        )
        .optional()?;
    match kind {
        None => Ok(false),
        Some(kind) if kind == object.kind => Ok(true),
        Some(_) => Err(format!("Unexpected SQLite object type: {}", object.name).into()),
    }
}

fn require_origin(conn: &Connection) -> Result<()> {
    // Refuse unrelated SQLite files; never create an empty book database
    // over a database that happens to be named projects.sqlite3.
    for sql in [
        "SELECT id, rulate_book_id, rulate_url, title_ru FROM projects LIMIT 0",
        "SELECT id, login, site_user_id FROM rulate_accounts LIMIT 0",
        "SELECT id, project_id, source_book_id, source_url FROM project_sources LIMIT 0",
        "SELECT id, project_source_id, chapter_index, source_text FROM source_chapters LIMIT 0",
    ] {
        conn.prepare(sql)
            .map_err(|error| format!("Unrecognized legacy FUUL core schema: {error}"))?;
    }
    Ok(())
}

fn base_schema(catalog: &Catalog) -> Result<Connection> {
    let conn = Connection::open_in_memory()?;
    for table in &catalog.tables {
        conn.execute_batch(&table.sql)?;
    }
    Ok(conn)
}

fn plan_table(
    conn: &Connection,
    base: &Connection,
    catalog: &Catalog,
    table: &Object,
    plan: &mut Vec<String>,
) -> Result<()> {
    let expected = columns(base, &table.name)?;
    let mut actual = if object_exists(conn, table)? {
        columns(conn, &table.name)?
    } else {
        plan.push(table.sql.clone());
        expected.clone()
    };
    for add in catalog.columns.iter().filter(|add| add.table == table.name) {
        if actual.insert(add.name.clone()) {
            plan.push(add.sql());
        }
    }
    // Historical explicit compatibility operations are authoritative.
    // Unknown missing base/identity fields require review, not guessed data.
    if let Some(missing) = expected.difference(&actual).next() {
        return Err(format!("Unsupported legacy schema: {}.{missing}", table.name).into());
    }
    Ok(())
}

fn migration_plan(conn: &Connection, catalog: &Catalog) -> Result<Vec<String>> {
    let base = base_schema(catalog)?;
    let mut plan = Vec::new();
    for table in &catalog.tables {
        plan_table(conn, &base, catalog, table, &mut plan)?;
    }
    // All tables and additive columns must exist before dependent indexes
    // and triggers, including the historical partial unique index.
    for object in &catalog.objects {
        if !object_exists(conn, object)? {
            plan.push(object.sql.clone());
        }
    }
    Ok(plan)
}

fn verify_schema(conn: &Connection, catalog: &Catalog) -> Result<()> {
    for table in &catalog.tables {
        if !object_exists(conn, table)? {
            return Err(format!("Missing migrated table: {}", table.name).into());
        }
    }
    for add in &catalog.columns {
        if !columns(conn, &add.table)?.contains(&add.name) {
            return Err(format!("Missing migrated field: {}.{}", add.table, add.name).into());
        }
    }
    Ok(())
}

fn repair_summary(conn: &Connection, catalog: &Catalog) -> Result<()> {
    let missing: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM projects p
         LEFT JOIN project_runtime_summary s ON s.project_id=p.id
         WHERE s.project_id IS NULL OR s.summary_version<2)",
        [],
        |row| row.get(0),
    )?;
    if missing {
        conn.execute_batch(&catalog.summary_backfill)?;
    }
    Ok(())
}

fn apply(conn: &Connection, catalog: &Catalog, plan: &[String]) -> Result<()> {
    for statement in plan {
        conn.execute_batch(statement)?;
    }
    if plan
        .iter()
        .any(|sql| sql.starts_with("ALTER TABLE project_runtime_summary ADD COLUMN rulate_"))
    {
        conn.execute_batch(
            "UPDATE project_runtime_summary SET summary_version=1 WHERE summary_version=2",
        )?;
    }
    conn.execute_batch(&catalog.edited_backfill)?;
    repair_summary(conn, catalog)?;
    verify_schema(conn, catalog)?;
    snapshot::quick_check(conn)
}

/// Caller holds both exclusive native profile locks and has allowed SQLite
/// to recover its journals. A verified backup of projects.sqlite3 only is
/// retained in the original profile before any DDL. Failure rolls back.
pub fn migrate_projects(root: &Path) -> Result<()> {
    workspace_profile::check_candidate(root)?;
    let database = root.join("projects.sqlite3");
    let catalog: Catalog = serde_json::from_str(include_str!("legacy_schema/catalog.json"))?;
    let mut conn = Connection::open_with_flags(&database, OpenFlags::SQLITE_OPEN_READ_WRITE)?;
    conn.busy_timeout(Duration::from_secs(5))?;
    conn.pragma_update(None, "foreign_keys", true)?;
    conn.pragma_update(None, "synchronous", "FULL")?;
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    require_origin(&tx)?;
    let plan = migration_plan(&tx, &catalog)?;
    if plan.is_empty() {
        repair_summary(&tx, &catalog)?;
    } else {
        snapshot::backup_before_schema_change_at(root, &database).map_err(|error| {
            format!("Cannot back up projects.sqlite3 before migration: {error}")
        })?;
        apply(&tx, &catalog, &plan)
            .map_err(|error| format!("Legacy project schema migration rolled back: {error}"))?;
        println!("Legacy project schema: {} additive operations", plan.len());
    }
    tx.commit()?;
    Ok(())
}
