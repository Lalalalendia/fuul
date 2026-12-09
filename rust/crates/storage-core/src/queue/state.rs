//! Single coordinated writer and short coherent reads of the in-memory DB.
use super::schema;
use crate::Result;
use rusqlite::{Connection, Transaction, TransactionBehavior};
use serde_json::Value;
use std::sync::{
    atomic::{AtomicU64, Ordering},
    Mutex,
};

pub struct Claim {
    pub task_id: String,
    pub payload: Value,
    pub request_cost: i64,
}

#[derive(Clone, Copy)]
pub enum Requeue {
    Front,
    Retry,
}

pub struct Queue {
    conn: Mutex<Connection>,
    revision: AtomicU64,
    recovery_cache: Mutex<Option<(u64, Value)>>,
}

impl Queue {
    pub fn new() -> Result<Self> {
        let mut conn = Connection::open_in_memory()?;
        schema::initialize(&mut conn)?;
        Ok(Self::from_connection(conn))
    }

    pub(crate) fn from_connection(conn: Connection) -> Self {
        Self {
            conn: Mutex::new(conn),
            revision: AtomicU64::new(0),
            recovery_cache: Mutex::new(None),
        }
    }

    pub fn revision(&self) -> u64 {
        self.revision.load(Ordering::Acquire)
    }

    pub(crate) fn read<T>(&self, f: impl FnOnce(&Connection) -> Result<T>) -> Result<T> {
        let conn = self.conn.lock().map_err(|_| "queue lock poisoned")?;
        f(&conn)
    }

    pub(crate) fn cached_recovery(
        &self,
        build: impl FnOnce(&Connection) -> Result<Value>,
    ) -> Result<Value> {
        self.read(|conn| {
            let revision = self.revision();
            let mut cache = self
                .recovery_cache
                .lock()
                .map_err(|_| "recovery cache poisoned")?;
            if let Some((saved, value)) = cache.as_ref() {
                if *saved == revision {
                    return Ok(value.clone());
                }
            }
            let value = build(conn)?;
            *cache = Some((revision, value.clone()));
            Ok(value)
        })
    }

    pub(crate) fn write<T>(&self, f: impl FnOnce(&Transaction<'_>) -> Result<T>) -> Result<T> {
        let mut conn = self.conn.lock().map_err(|_| "queue lock poisoned")?;
        let before = conn.total_changes();
        let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let result = f(&tx)?;
        let changed = tx.total_changes() != before;
        tx.commit()?;
        if changed {
            self.revision.fetch_add(1, Ordering::Release);
        }
        Ok(result)
    }
}
