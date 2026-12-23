use super::schema;
use crate::{sqlite_value, Result};
use rusqlite::{Connection, Params};
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};
use std::{fs, path::Path, time::Duration};

pub struct QualityStore {
    pub(super) conn: Connection,
}

impl QualityStore {
    /// Existing project quality DB only; never initialize or migrate it.
    pub(crate) fn open_audit(path: &Path) -> Result<Self> {
        Ok(Self {
            conn: crate::open_read_only(path)?,
        })
    }

    pub fn open(project: &Path) -> Result<Self> {
        fs::create_dir_all(project)?;
        let path = project.join("translation_quality.sqlite");
        let existed = path.is_file();
        let mut conn = Connection::open(&path)?;
        conn.busy_timeout(Duration::from_secs(15))?;
        conn.pragma_update(None, "foreign_keys", true)?;
        conn.pragma_update(None, "synchronous", "NORMAL")?;
        schema::initialize(&mut conn, existed.then_some(path.as_path()))?;
        conn.pragma_update(None, "journal_mode", "WAL")?;
        Ok(Self { conn })
    }
}

pub(super) fn sha(text: &str) -> String {
    format!("{:x}", Sha256::digest(text.as_bytes()))
}

pub(super) fn path(value: &str) -> String {
    value.replace('\\', "/").trim_start_matches('/').to_owned()
}

pub(super) fn field<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().unwrap_or("")
}

pub(super) fn required<'a>(value: &'a Value, key: &str) -> Result<&'a str> {
    value[key]
        .as_str()
        .filter(|v| !v.is_empty())
        .ok_or_else(|| format!("missing {key}").into())
}

pub(super) fn default<'a>(value: &'a Value, key: &str, fallback: &'a str) -> &'a str {
    let value = field(value, key);
    if value.is_empty() {
        fallback
    } else {
        value
    }
}

pub(super) fn time(now: f64) -> Result<()> {
    if !now.is_finite() {
        return Err("invalid quality timestamp".into());
    }
    Ok(())
}

pub(super) fn query<P: Params>(conn: &Connection, sql: &str, params: P) -> Result<Vec<Value>> {
    let mut statement = conn.prepare(sql)?;
    let names = statement
        .column_names()
        .iter()
        .map(|name| name.to_string())
        .collect::<Vec<_>>();
    let mut rows = statement.query(params)?;
    let mut out = Vec::new();
    while let Some(row) = rows.next()? {
        let mut item = Map::new();
        for (index, name) in names.iter().enumerate() {
            item.insert(name.clone(), sqlite_value(row.get_ref(index)?)?);
        }
        out.push(Value::Object(item));
    }
    Ok(out)
}

// Python json.dumps(ensure_ascii=False, sort_keys=True) for stored metadata
// and unresolved-finding signature compatibility, not a wire prompt.
pub(super) fn canonical(value: &Value) -> String {
    match value {
        Value::Array(values) => format!(
            "[{}]",
            values.iter().map(canonical).collect::<Vec<_>>().join(", ")
        ),
        Value::Object(values) => format!(
            "{{{}}}",
            values
                .iter()
                .map(|(key, value)| {
                    format!("{}: {}", Value::String(key.clone()), canonical(value))
                })
                .collect::<Vec<_>>()
                .join(", ")
        ),
        _ => value.to_string(),
    }
}
