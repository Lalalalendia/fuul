//! Session-scoped owners and worker key lease; no execution dependencies.
use crate::{
    model_state::{card, ModelState},
    types::{Error, Result},
};
use fuul_provider_core::{
    key_pool::KeyPool,
    network::{Config, Controller},
    scheduler_registry::Registry,
    transport::GeminiClient,
};
use fuul_storage_core::{
    key_settings::KeySettings,
    rpd_ledger::{key_hash, RpdLedger},
};
use serde_json::Value;
use std::{
    path::Path,
    sync::{Arc, Mutex},
    time::Instant,
};

pub struct Session {
    pub(crate) provider: Value,
    pub(crate) client: GeminiClient,
    pub(crate) pool: KeyPool,
    pub(crate) ledger: Arc<RpdLedger>,
    pub(crate) schedulers: Registry,
    pub(crate) network: Arc<Mutex<Controller>>,
    pub(crate) clock: Instant,
    pub(crate) models: ModelState,
    pub(crate) settings: Option<KeySettings>,
    pub(crate) saved_keys: Vec<Value>,
}

impl Session {
    pub fn open(
        provider: Value,
        proxy: &Value,
        keys: Vec<String>,
        ledger_path: &Path,
        network: Config,
    ) -> Result<Self> {
        if keys.is_empty()
            || keys
                .iter()
                .any(|key| key.trim().is_empty() || key.trim() != key)
        {
            return Err(Error::InvalidConfiguration);
        }
        let client =
            GeminiClient::new(&provider, proxy).map_err(|_| Error::InvalidConfiguration)?;
        Ok(Self {
            provider,
            client,
            pool: KeyPool::new(keys).map_err(|_| Error::InvalidConfiguration)?,
            ledger: Arc::new(RpdLedger::open(ledger_path).map_err(|_| Error::Storage)?),
            schedulers: Registry::default(),
            network: Arc::new(Mutex::new(Controller::new(network))),
            clock: Instant::now(),
            models: ModelState::default(),
            settings: None,
            saved_keys: Vec::new(),
        })
    }

    pub fn lease_key(&self) -> Result<Option<KeyLease<'_>>> {
        let key = self.pool.next_key().map_err(|_| Error::Admission)?;
        Ok(key.map(|key| KeyLease { session: self, key }))
    }

    /// Acquire exactly the reviewed saved key, never a substitute.
    pub fn lease_key_hash(&self, expected: &str) -> Result<Option<KeyLease<'_>>> {
        let key = self
            .pool
            .lease_matching(|key| key_hash(key) == expected)
            .map_err(|_| Error::Admission)?;
        Ok(key.map(|key| KeyLease { session: self, key }))
    }

    pub fn model_state(&self) -> Result<Value> {
        self.models.snapshot()
    }

    pub(crate) fn model(&self, id: &str) -> Result<&Value> {
        card(&self.provider, id).ok_or(Error::InvalidConfiguration)
    }
}

/// A worker lease, not an individual request permit. Multiple concurrent
/// requests from the same worker still share its model scheduler.
pub struct KeyLease<'a> {
    pub(crate) session: &'a Session,
    pub(crate) key: String,
}

impl Drop for KeyLease<'_> {
    fn drop(&mut self) {
        let _ = self.session.pool.release(&self.key);
    }
}

impl KeyLease<'_> {
    pub fn matches_key_hash(&self, expected: &str) -> bool {
        key_hash(&self.key) == expected
    }

    pub fn pause(&self) -> Result<()> {
        self.session
            .pool
            .pause(&self.key)
            .map_err(|_| Error::Admission)
    }

    pub fn exhaust(&self) -> Result<()> {
        self.session
            .pool
            .exhaust(&self.key)
            .map_err(|_| Error::Admission)
    }
}
