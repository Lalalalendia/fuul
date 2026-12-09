//! Single coordinated writer and short coherent reads of the in-memory DB.
use super::schema;
use crate::Result;
use rusqlite::{Connection, Transaction, TransactionBehavior};
use serde_json::Value;
use std::sync::Mutex;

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
        }
    }

    pub(crate) fn read<T>(&self, f: impl FnOnce(&Connection) -> Result<T>) -> Result<T> {
        let conn = self.conn.lock().map_err(|_| "queue lock poisoned")?;
        f(&conn)
    }

    pub(crate) fn write<T>(&self, f: impl FnOnce(&Transaction<'_>) -> Result<T>) -> Result<T> {
        let mut conn = self.conn.lock().map_err(|_| "queue lock poisoned")?;
        let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let result = f(&tx)?;
        tx.commit()?;
        Ok(result)
    }
}
