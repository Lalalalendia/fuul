//! A single network controller per session identity, shared across keys.
use crate::{
    network::{Config, Controller},
    Result,
};
use serde_json::{Map, Value};
use std::{
    collections::HashMap,
    sync::{Arc, Mutex},
};

pub type Shared = Arc<Mutex<Controller>>;

#[derive(Default)]
pub struct Registry {
    controllers: Mutex<HashMap<String, Shared>>,
}

impl Registry {
    pub fn get(&self, identity: &str, now: f64, max: usize, interval: f64) -> Result<Shared> {
        let identity = if identity.is_empty() {
            "default"
        } else {
            identity
        };
        let mut controllers = self
            .controllers
            .lock()
            .map_err(|_| "network registry poisoned")?;
        if let Some(controller) = controllers.get(identity).cloned() {
            drop(controllers);
            controller
                .lock()
                .map_err(|_| "network controller poisoned")?
                .update_limits(now, max, interval);
            return Ok(controller);
        }
        let controller = Arc::new(Mutex::new(Controller::new(Config::new(max, interval))));
        controllers.insert(identity.to_owned(), Arc::clone(&controller));
        Ok(controller)
    }

    pub fn snapshot(&self, now: f64) -> Result<Value> {
        let controllers = self
            .controllers
            .lock()
            .map_err(|_| "network registry poisoned")?
            .clone();
        let mut out = Map::new();
        for (id, controller) in controllers {
            let state = controller
                .lock()
                .map_err(|_| "network controller poisoned")?
                .snapshot(now);
            out.insert(id, state);
        }
        Ok(Value::Object(out))
    }

    pub fn clear(&self) -> Result<()> {
        self.controllers
            .lock()
            .map_err(|_| "network registry poisoned")?
            .clear();
        Ok(())
    }
}
