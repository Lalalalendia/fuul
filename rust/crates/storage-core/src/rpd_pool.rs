//! Bounded reusable SQLite WAL connections, matching the original eight-slot pool.
use crate::Result;
use rusqlite::Connection;
use std::{
    ops::{Deref, DerefMut},
    path::{Path, PathBuf},
    sync::{Condvar, Mutex},
    time::Duration,
};

const CAPACITY: usize = 8;

struct State {
    idle: Vec<Connection>,
    opened: usize,
}

pub(crate) struct Pool {
    path: PathBuf,
    state: Mutex<State>,
    available: Condvar,
}

pub(crate) struct Lease<'a> {
    pool: &'a Pool,
    connection: Option<Connection>,
}

fn connect(path: &Path) -> Result<Connection> {
    let conn = Connection::open(path)?;
    conn.busy_timeout(Duration::from_secs(10))?;
    conn.execute_batch(
        "PRAGMA journal_mode=WAL;
         PRAGMA synchronous=NORMAL;
         PRAGMA temp_store=MEMORY;",
    )?;
    Ok(conn)
}

impl Pool {
    pub(crate) fn new(path: &Path, schema: &str) -> Result<Self> {
        if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
            std::fs::create_dir_all(parent)?;
        }
        let existed = path.is_file();
        let conn = connect(path)?;
        if existed {
            crate::snapshot::backup_for_missing_ddl(path, &conn, &[schema])?;
        }
        conn.execute_batch(schema)?;
        Ok(Self {
            path: path.to_owned(),
            state: Mutex::new(State {
                idle: vec![conn],
                opened: 1,
            }),
            available: Condvar::new(),
        })
    }

    pub(crate) fn get(&self) -> Result<Lease<'_>> {
        let mut state = self
            .state
            .lock()
            .map_err(|_| "RPD connection pool poisoned")?;
        loop {
            if let Some(connection) = state.idle.pop() {
                return Ok(Lease {
                    pool: self,
                    connection: Some(connection),
                });
            }
            if state.opened < CAPACITY {
                state.opened += 1;
                drop(state);
                return self.open_reserved();
            }
            state = self
                .available
                .wait(state)
                .map_err(|_| "RPD connection pool poisoned")?;
        }
    }

    fn open_reserved(&self) -> Result<Lease<'_>> {
        match connect(&self.path) {
            Ok(connection) => Ok(Lease {
                pool: self,
                connection: Some(connection),
            }),
            Err(error) => {
                let mut state = self
                    .state
                    .lock()
                    .map_err(|_| "RPD connection pool poisoned")?;
                state.opened -= 1;
                self.available.notify_one();
                Err(error)
            }
        }
    }
}

impl Deref for Lease<'_> {
    type Target = Connection;

    fn deref(&self) -> &Connection {
        self.connection.as_ref().expect("live connection lease")
    }
}

impl DerefMut for Lease<'_> {
    fn deref_mut(&mut self) -> &mut Connection {
        self.connection.as_mut().expect("live connection lease")
    }
}

impl Drop for Lease<'_> {
    fn drop(&mut self) {
        if let Some(connection) = self.connection.take() {
            if let Ok(mut state) = self.pool.state.lock() {
                // A failed transaction rollback must not be returned as a usable connection.
                if connection.is_autocommit() {
                    state.idle.push(connection);
                } else {
                    state.opened -= 1;
                }
                self.pool.available.notify_one();
            }
        }
    }
}
