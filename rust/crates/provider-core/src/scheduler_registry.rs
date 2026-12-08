//! Owner-scoped scheduler buckets survive worker rotation. The key stays
//! private in memory; diagnostic snapshots expose only the historical suffix.
use crate::{
    scheduler::{Limits, Scheduler},
    Result,
};
use serde_json::{Map, Value};
use std::{
    collections::HashMap,
    sync::{Arc, Mutex},
};

type Identity = (String, String, String);
pub type Bucket = Arc<Mutex<Scheduler>>;

#[derive(Default)]
pub struct Registry {
    buckets: Mutex<HashMap<Identity, Bucket>>,
}

impl Registry {
    pub fn get(&self, provider: &str, key: &str, model: &str, limits: Limits) -> Result<Bucket> {
        let identity = (
            if provider.is_empty() {
                "unknown"
            } else {
                provider
            }
            .to_owned(),
            key.to_owned(),
            if model.is_empty() { "unknown" } else { model }.to_owned(),
        );
        let bucket = self
            .buckets
            .lock()
            .map_err(|_| "scheduler registry poisoned")?
            .entry(identity)
            .or_insert_with(|| Arc::new(Mutex::new(Scheduler::new(limits, None))))
            .clone();
        bucket
            .lock()
            .map_err(|_| "scheduler bucket poisoned")?
            .tighten(limits);
        Ok(bucket)
    }

    pub fn snapshot(&self, now: f64) -> Result<Value> {
        let buckets: Vec<_> = self
            .buckets
            .lock()
            .map_err(|_| "scheduler registry poisoned")?
            .iter()
            .map(|(id, b)| (id.clone(), Arc::clone(b)))
            .collect();
        let mut result = Map::new();
        for ((provider, key, model), bucket) in buckets {
            let suffix: String = key
                .chars()
                .rev()
                .take(4)
                .collect::<Vec<_>>()
                .into_iter()
                .rev()
                .collect();
            let label = format!("{provider}|…{suffix}|{model}");
            let state = bucket
                .lock()
                .map_err(|_| "scheduler bucket poisoned")?
                .snapshot(now);
            result.insert(label, state);
        }
        Ok(Value::Object(result))
    }

    pub fn clear(&self) -> Result<()> {
        self.buckets
            .lock()
            .map_err(|_| "scheduler registry poisoned")?
            .clear();
        Ok(())
    }
}
