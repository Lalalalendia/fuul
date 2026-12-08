//! Shared project-store connection and checked SQL helpers.
use crate::{sqlite_value, Result};
use rusqlite::{Connection, Params};
use serde_json::{Map, Value};

pub struct ProjectStore {
    pub(super) conn: Connection,
}

pub(super) fn clean(s: &str) -> &str {
    s.trim_matches(|c: char| c.is_whitespace() || ('\u{001c}'..='\u{001f}').contains(&c))
}
pub(super) fn require_id(id: i64) -> Result<()> {
    if id <= 0 {
        return Err("Некорректный идентификатор".into());
    }
    Ok(())
}
pub(super) fn changed(n: usize, message: &str) -> Result<()> {
    if n != 1 {
        return Err(message.to_owned().into());
    }
    Ok(())
}
pub(super) fn query<P: Params>(conn: &Connection, sql: &str, params: P) -> Result<Vec<Value>> {
    let mut stmt = conn.prepare(sql)?;
    let names = stmt
        .column_names()
        .iter()
        .map(|n| n.to_string())
        .collect::<Vec<_>>();
    let mut rows = stmt.query(params)?;
    let mut result = Vec::new();
    while let Some(row) = rows.next()? {
        let mut item = Map::new();
        for (i, name) in names.iter().enumerate() {
            item.insert(name.clone(), sqlite_value(row.get_ref(i)?)?);
        }
        result.push(Value::Object(item));
    }
    Ok(result)
}
pub(super) fn one<P: Params>(conn: &Connection, sql: &str, params: P) -> Result<Value> {
    Ok(query(conn, sql, params)?
        .into_iter()
        .next()
        .unwrap_or(Value::Null))
}
