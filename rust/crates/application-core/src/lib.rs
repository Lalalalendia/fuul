//! Session-owned Gemini attempt executor. A worker leases a key across tasks;
//! this layer owns the request gates, never hidden retries or chapter writes.
mod admission;
mod policy;
mod quota;

use admission::{NetworkGrant, SchedulerGrant};
use fuul_provider_core::{
    key_pool::KeyPool,
    network::{Config, Controller},
    network_registry::Shared,
    scheduler_registry::Registry,
    transport::{Attempt, Cancellation, GeminiClient, PreparedRequest, TransportResult},
};
use fuul_storage_core::rpd_ledger::RpdLedger;
use quota::Quota;
use serde_json::Value;
use std::{
    future::Future,
    path::Path,
    sync::{Arc, Mutex},
    time::Instant,
};

#[derive(Debug, PartialEq, Eq)]
pub enum Error {
    InvalidConfiguration,
    InvalidEnvelope,
    Cancelled,
    Draining,
    Budget { remaining: i64, required: i64 },
    Storage,
    Admission,
    Transport,
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{self:?}")
    }
}

impl std::error::Error for Error {}

type Result<T> = std::result::Result<T, Error>;

#[derive(Clone, Copy)]
pub struct Request<'a> {
    pub model_id: &'a str,
    pub settings: &'a Value,
    pub role: &'a str,
    pub cancel: &'a Cancellation,
    pub drain: &'a Cancellation,
}

impl Request<'_> {
    fn allowed(self) -> Result<()> {
        if self.cancel.is_cancelled() {
            Err(Error::Cancelled)
        } else if self.drain.is_cancelled() {
            Err(Error::Draining)
        } else {
            Ok(())
        }
    }
}

pub struct Execution {
    pub attempt: Attempt,
    pub remaining_before: Option<i64>,
    pub remaining_after: Option<i64>,
}

pub struct Session {
    provider: Value,
    client: GeminiClient,
    pool: KeyPool,
    ledger: Arc<RpdLedger>,
    schedulers: Registry,
    network: Shared,
    clock: Instant,
}

impl Session {
    pub fn open(
        provider: Value,
        proxy: &Value,
        keys: Vec<String>,
        ledger_path: &Path,
        network: Config,
    ) -> Result<Self> {
        if keys.is_empty() || keys.iter().any(|key| key.trim().is_empty() || key.trim() != key) {
            return Err(Error::InvalidConfiguration);
        }
        let client = GeminiClient::new(&provider, proxy).map_err(|_| Error::InvalidConfiguration)?;
        Ok(Self {
            provider,
            client,
            pool: KeyPool::new(keys).map_err(|_| Error::InvalidConfiguration)?,
            ledger: Arc::new(RpdLedger::open(ledger_path).map_err(|_| Error::Storage)?),
            schedulers: Registry::default(),
            network: Arc::new(Mutex::new(Controller::new(network))),
            clock: Instant::now(),
        })
    }

    pub fn lease_key(&self) -> Result<Option<KeyLease<'_>>> {
        let key = self.pool.next_key().map_err(|_| Error::Admission)?;
        Ok(key.map(|key| KeyLease { session: self, key }))
    }

    fn model(&self, id: &str) -> Result<&Value> {
        self.provider["models"]
            .as_object()
            .and_then(|models| models.values().find(|card| card["id"].as_str() == Some(id)))
            .ok_or(Error::InvalidConfiguration)
    }
}

/// A worker lease, not an individual request permit. Multiple concurrent
/// requests from the same worker still share its model scheduler.
pub struct KeyLease<'a> {
    session: &'a Session,
    key: String,
}

impl Drop for KeyLease<'_> {
    fn drop(&mut self) {
        let _ = self.session.pool.release(&self.key);
    }
}

impl KeyLease<'_> {
    pub fn pause(&self) -> Result<()> {
        self.session.pool.pause(&self.key).map_err(|_| Error::Admission)
    }

    pub fn exhaust(&self) -> Result<()> {
        self.session.pool.exhaust(&self.key).map_err(|_| Error::Admission)
    }

    pub async fn execute(
        &self,
        input: Request<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Execution> {
        self.execute_with(input, |prepared| {
            self.session.client.send_prepared(prepared, input.cancel, observer)
        })
        .await
    }

    async fn execute_with<F, Fut>(&self, input: Request<'_>, send: F) -> Result<Execution>
    where
        F: FnOnce(PreparedRequest) -> Fut,
        Fut: Future<Output = TransportResult<Attempt>>,
    {
        input.allowed()?;
        if !self.session.pool.check(&self.key).map_err(|_| Error::Admission)? {
            return Err(Error::Admission);
        }
        let session = self.session;
        let model = session.model(input.model_id)?;
        let settings = policy::role_settings(input.settings, input.role);
        let token_cost = policy::envelope(model, &session.provider, &settings)?;
        let prepared = session
            .client
            .prepare(model, &settings, &self.key)
            .map_err(|_| Error::InvalidConfiguration)?;
        let quota = Quota::new(session, &self.key, model, input.role);
        quota.preflight().await?;
        let bucket = session
            .schedulers
            .get("gemini", &self.key, input.model_id, policy::limits(model, &session.provider))
            .map_err(|_| Error::Admission)?;
        let mut scheduler = SchedulerGrant::acquire(bucket, session.clock, input, token_cost).await?;
        quota.preflight().await?;
        let network = NetworkGrant::acquire(session.network.clone(), session.clock, input).await?;
        input.allowed()?;
        // Own both guards in the blocking task. If the async caller is dropped,
        // SQLite cannot finish a charge after the scheduler was already refunded.
        let cancel = input.cancel.clone();
        let drain = input.drain.clone();
        let (mut scheduler, mut network, before, after) =
            tokio::task::spawn_blocking(move || {
                if cancel.is_cancelled() {
                    return Err(Error::Cancelled);
                }
                if drain.is_cancelled() {
                    return Err(Error::Draining);
                }
                let (before, after) = quota.consume()?;
                scheduler.started();
                Ok((scheduler, network, before, after))
            })
            .await
            .map_err(|_| Error::Storage)??;
        let attempt = send(prepared).await.map_err(|_| Error::Transport)?;
        let (outcome, delay) = policy::health(&attempt.outcome);
        network.finish(outcome, delay)?;
        scheduler.backoff(&attempt.outcome)?;
        Ok(Execution {
            attempt,
            remaining_before: before,
            remaining_after: after,
        })
    }
}

#[cfg(test)]
mod tests;
