//! Durable provider-start ledger, interoperable with the original Python SQLite schema.
use crate::{rpd_pool::Pool, Result};
use rusqlite::{
    params, params_from_iter, types::Value as SqlValue, Connection, TransactionBehavior,
};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{collections::HashSet, path::Path};

const SCHEMA: &str = "
    CREATE TABLE IF NOT EXISTS request_ledger (
        request_id TEXT PRIMARY KEY,
        key_hash TEXT NOT NULL,
        provider TEXT NOT NULL DEFAULT '',
        model_id TEXT NOT NULL,
        started_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_rpd_key_model_time
    ON request_ledger(key_hash, model_id, started_at);
    CREATE INDEX IF NOT EXISTS idx_rpd_key_provider_time
    ON request_ledger(key_hash, provider, started_at);
";

// Random UUIDv4-shaped identifier, not a credential or authentication token.
// Use SQLite's existing RNG rather than introducing another runtime dependency.
const INSERT_START: &str = "
    INSERT INTO request_ledger(request_id,key_hash,provider,model_id,started_at)
    VALUES(lower(hex(randomblob(6)) || '4' || substr(hex(randomblob(2)),2,3) ||
        substr('89ab',abs(random()%4)+1,1) || substr(hex(randomblob(2)),2,3) ||
        hex(randomblob(6))),?1,?2,?3,?4)
";

pub struct RpdLedger {
    pool: Pool,
}

/// Shared-model counting is opt-in. Some(&[]) counts nothing, exactly as Python.
pub struct Scope<'a> {
    pub key: &'a str,
    pub provider: &'a str,
    pub model: &'a str,
    pub since: f64,
    pub shared_models: Option<&'a [String]>,
}

pub type Admission = (bool, Option<i64>, Option<i64>, i64);

/// Inspection only: no schema creation, legacy migration or provider starts.
pub struct RpdReadView {
    conn: Connection,
}

impl RpdReadView {
    pub fn open(path: &Path) -> Result<Self> {
        Ok(Self {
            conn: crate::open_read_only(path)?,
        })
    }

    pub fn count_requests(&self, scope: &Scope<'_>) -> Result<i64> {
        validate_time(scope.since)?;
        count(&self.conn, &key_hash(scope.key), scope)
    }
}

pub fn key_hash(key: &str) -> String {
    format!("{:x}", Sha256::digest(key.as_bytes()))
}

fn validate_time(time: f64) -> Result<()> {
    if time.is_finite() {
        Ok(())
    } else {
        Err("non-finite RPD timestamp".into())
    }
}

fn count(conn: &Connection, hash: &str, scope: &Scope<'_>) -> Result<i64> {
    let Some(models) = scope.shared_models else {
        return Ok(conn.query_row(
            "SELECT COUNT(*) FROM request_ledger WHERE key_hash=? AND model_id=? AND started_at>?",
            params![hash, scope.model, scope.since],
            |r| r.get(0),
        )?);
    };
    let mut seen = HashSet::new();
    let models: Vec<_> = models
        .iter()
        .filter(|s| !s.is_empty() && seen.insert(s.as_str()))
        .collect();
    if models.is_empty() {
        return Ok(0);
    }
    let marks = vec!["?"; models.len()].join(",");
    let sql = format!("SELECT COUNT(*) FROM request_ledger WHERE key_hash=? AND provider=? AND started_at>? AND model_id IN ({marks})");
    let mut arguments = vec![
        SqlValue::from(hash.to_owned()),
        SqlValue::from(scope.provider.to_owned()),
        SqlValue::from(scope.since),
    ];
    arguments.extend(models.into_iter().map(|s| SqlValue::from(s.clone())));
    Ok(conn.query_row(&sql, params_from_iter(arguments), |r| r.get(0))?)
}

fn remaining(limit: i64, used: i64) -> Option<i64> {
    (limit > 0).then(|| (limit - used).max(0))
}

impl RpdLedger {
    pub fn open(path: &Path) -> Result<Self> {
        Ok(Self {
            pool: Pool::new(path, SCHEMA)?,
        })
    }

    pub fn count_requests(&self, scope: &Scope<'_>) -> Result<i64> {
        validate_time(scope.since)?;
        let conn = self.pool.get()?;
        count(&conn, &key_hash(scope.key), scope)
    }

    pub fn timestamps(&self, key: &str, model: &str) -> Result<Vec<f64>> {
        let conn = self.pool.get()?;
        let mut statement = conn.prepare(
            "SELECT started_at FROM request_ledger WHERE key_hash=? AND model_id=? ORDER BY started_at ASC",
        )?;
        let rows = statement.query_map(params![key_hash(key), model], |r| r.get(0))?;
        Ok(rows.collect::<rusqlite::Result<Vec<_>>>()?)
    }

    /// Check the active window and append one actual provider start in the
    /// same IMMEDIATE transaction. Required is a runway check, not a charge.
    pub fn try_consume(
        &self,
        scope: &Scope<'_>,
        limit: i64,
        required: i64,
        now: f64,
    ) -> Result<Admission> {
        validate_time(scope.since)?;
        validate_time(now)?;
        let hash = key_hash(scope.key);
        let mut conn = self.pool.get()?;
        let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let used = count(&tx, &hash, scope)?;
        let before = remaining(limit, used);
        if before.is_some_and(|n| n < required.max(1)) {
            tx.commit()?;
            return Ok((false, before, before, used));
        }
        tx.execute(
            INSERT_START,
            params![hash, scope.provider, scope.model, now],
        )?;
        // Historical Python grace interval; keep identical key-wide pruning.
        tx.execute(
            "DELETE FROM request_ledger WHERE key_hash=? AND started_at<=?",
            params![hash, scope.since - 3600.0],
        )?;
        tx.commit()?;
        let after = used + 1;
        Ok((true, before, remaining(limit, after), after))
    }

    pub fn import_legacy(
        &self,
        key: &str,
        provider: &str,
        model: &str,
        records: &[Value],
    ) -> Result<usize> {
        let hash = key_hash(key);
        let rows = legacy_rows(&hash, model, records);
        let conn = self.pool.get()?;
        let mut added = 0;
        for (id, ts) in rows {
            added += conn.execute(
                "INSERT OR IGNORE INTO request_ledger(request_id,key_hash,provider,model_id,started_at) VALUES(?,?,?,?,?)",
                params![id, hash, provider, model, ts],
            )?;
        }
        Ok(added)
    }
}

fn timestamp(value: &Value) -> Option<f64> {
    let parsed = value
        .as_f64()
        .or_else(|| value.as_str().and_then(|s| s.trim().parse().ok()))
        .or_else(|| value.as_bool().map(|b| if b { 1.0 } else { 0.0 }))?;
    parsed.is_finite().then_some(parsed)
}

fn legacy_rows(hash: &str, model: &str, records: &[Value]) -> Vec<(String, f64)> {
    let mut rows = Vec::new();
    for record in records {
        let (id, raw) = if record.is_object() {
            (record["id"].as_str().unwrap_or("").trim(), &record["ts"])
        } else {
            ("", record)
        };
        let Some(ts) = timestamp(raw) else { continue };
        let id = if id.is_empty() {
            let identity = format!("legacy|{hash}|{model}|{ts:.9}|{}", rows.len());
            format!("{:x}", Sha256::digest(identity.as_bytes()))
        } else {
            id.to_owned()
        };
        rows.push((id, ts));
    }
    rows
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        sync::Arc,
        thread,
        time::{SystemTime, UNIX_EPOCH},
    };

    #[test]
    fn concurrent_admission_across_independent_instances() {
        let folder = std::env::temp_dir().join(format!(
            "fuul-rpd-test-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir(&folder).unwrap();
        let db = folder.join("rpd_ledger.sqlite3");
        let ledgers = [
            Arc::new(RpdLedger::open(&db).unwrap()),
            Arc::new(RpdLedger::open(&db).unwrap()),
        ];
        let workers: Vec<_> = (0..40)
            .map(|i| {
                let ledger = Arc::clone(&ledgers[i % 2]);
                thread::spawn(move || {
                    let scope = Scope {
                        key: "synthetic-concurrent",
                        provider: "gemini",
                        model: "model",
                        since: 0.0,
                        shared_models: None,
                    };
                    ledger.try_consume(&scope, 15, 1, 100.0).unwrap().0
                })
            })
            .collect();
        let accepted = workers
            .into_iter()
            .map(|worker| worker.join().unwrap())
            .filter(|ok| *ok)
            .count();
        assert_eq!(accepted, 15);
        drop(ledgers);
        let reopened = RpdLedger::open(&db).unwrap();
        let scope = Scope {
            key: "synthetic-concurrent",
            provider: "gemini",
            model: "model",
            since: 0.0,
            shared_models: None,
        };
        assert_eq!(reopened.count_requests(&scope).unwrap(), 15);
        drop(reopened);
        std::fs::remove_dir_all(folder).unwrap();
    }
}
