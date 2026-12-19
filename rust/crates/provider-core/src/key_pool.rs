//! Session-owned key leases. No Debug implementation or credential logging.
use crate::Result;
use serde_json::{json, Value};
use std::collections::HashSet;
use std::sync::Mutex;

struct State {
    keys: Vec<String>,
    cursor: usize,
    exhausted: HashSet<String>,
    active: HashSet<String>,
    paused: HashSet<String>,
    map: Value,
}

pub struct KeyPool {
    state: Mutex<State>,
}

impl KeyPool {
    pub fn new(keys: Vec<String>) -> Result<Self> {
        if keys.is_empty() {
            return Err("Список API ключей не может быть пустым.".into());
        }
        let mut seen = HashSet::new();
        let keys = keys
            .into_iter()
            .filter(|key| seen.insert(key.clone()))
            .collect();
        Ok(Self {
            state: Mutex::new(State {
                keys,
                cursor: 0,
                exhausted: HashSet::new(),
                active: HashSet::new(),
                paused: HashSet::new(),
                map: json!({}),
            }),
        })
    }

    fn with<T>(&self, action: impl FnOnce(&mut State) -> T) -> Result<T> {
        let mut state = self.state.lock().map_err(|_| "key pool lock poisoned")?;
        Ok(action(&mut state))
    }

    pub fn next_key(&self) -> Result<Option<String>> {
        self.with(|s| {
            for _ in 0..s.keys.len() {
                let key = s.keys[s.cursor].clone();
                s.cursor = (s.cursor + 1) % s.keys.len();
                if s.usable(&key) && !s.active.contains(&key) {
                    s.active.insert(key.clone());
                    return Some(key);
                }
            }
            None
        })
    }

    /// Explicit selection shares the same active/paused/exhausted state.
    pub fn lease_matching(&self, matches: impl Fn(&str) -> bool) -> Result<Option<String>> {
        self.with(|s| {
            let key = s
                .keys
                .iter()
                .find(|key| s.usable(key) && !s.active.contains(*key) && matches(key))
                .cloned()?;
            s.active.insert(key.clone());
            Some(key)
        })
    }

    pub fn add_keys(&self, keys: &[String]) -> Result<Vec<String>> {
        self.with(|s| {
            let mut seen: HashSet<_> = s.keys.iter().cloned().collect();
            let added: Vec<_> = keys
                .iter()
                .filter(|key| !key.is_empty() && seen.insert((*key).clone()))
                .cloned()
                .collect();
            s.keys.extend(added.iter().cloned());
            added
        })
    }

    pub fn sync_active(&self, active: &[String]) -> Result<()> {
        self.with(|s| s.active = active.iter().cloned().collect())
    }

    pub fn update_map(&self, map: Value) -> Result<()> {
        if !map.is_object() {
            return Err("key map must be an object".into());
        }
        self.with(|s| s.map = map)
    }

    pub fn map(&self) -> Result<Value> {
        self.with(|s| s.map.clone())
    }

    pub fn check(&self, key: &str) -> Result<bool> {
        self.with(|s| s.usable(key))
    }

    pub fn usable_keys(&self) -> Result<Vec<String>> {
        self.with(|s| s.keys.iter().filter(|key| s.usable(key)).cloned().collect())
    }

    pub fn pause(&self, key: &str) -> Result<()> {
        self.with(|s| {
            if s.keys.iter().any(|k| k == key) {
                s.paused.insert(key.to_owned());
            }
        })
    }

    pub fn resume(&self, key: &str) -> Result<()> {
        self.with(|s| {
            s.paused.remove(key);
        })
    }

    pub fn exhaust(&self, key: &str) -> Result<()> {
        self.with(|s| {
            if s.keys.iter().any(|k| k == key) {
                s.exhausted.insert(key.to_owned());
            }
        })
    }

    pub fn release(&self, key: &str) -> Result<()> {
        self.with(|s| {
            s.active.remove(key);
        })
    }

    pub fn has_idle(&self) -> Result<bool> {
        self.with(|s| s.unavailable().len() < s.keys.len())
    }

    pub fn has_non_exhausted(&self) -> Result<bool> {
        self.with(|s| s.exhausted.len() < s.keys.len())
    }

    pub fn counts(&self) -> Result<Value> {
        self.with(|s| {
            let unavailable = s.unavailable();
            let reserve = s
                .keys
                .iter()
                .filter(|key| !unavailable.contains(key.as_str()))
                .count();
            json!({"active":s.active.len(),"reserve":reserve,"exhausted":s.exhausted.len(),
                "paused":s.paused.len(),"total":s.keys.len()})
        })
    }
}

impl State {
    fn usable(&self, key: &str) -> bool {
        !self.paused.contains(key) && !self.exhausted.contains(key)
    }

    fn unavailable(&self) -> HashSet<&str> {
        self.active
            .iter()
            .chain(&self.exhausted)
            .chain(&self.paused)
            .map(String::as_str)
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{sync::Arc, thread};

    #[test]
    fn exact_selection_never_substitutes_another_key() {
        let pool = KeyPool::new(vec!["first".into(), "second".into()]).unwrap();
        assert_eq!(
            pool.lease_matching(|k| k == "second").unwrap().as_deref(),
            Some("second")
        );
        assert!(pool.lease_matching(|k| k == "second").unwrap().is_none());
        assert_eq!(pool.next_key().unwrap().as_deref(), Some("first"));
        pool.release("second").unwrap();
        pool.pause("second").unwrap();
        assert!(pool.lease_matching(|k| k == "second").unwrap().is_none());
        pool.resume("second").unwrap();
        assert_eq!(
            pool.lease_matching(|k| k == "second").unwrap().as_deref(),
            Some("second")
        );
        pool.release("second").unwrap();
        pool.exhaust("second").unwrap();
        assert!(pool.lease_matching(|k| k == "second").unwrap().is_none());
        assert!(pool.lease_matching(|k| k == "absent").unwrap().is_none());
    }

    #[test]
    fn concurrent_leases_are_unique() {
        let pool = Arc::new(KeyPool::new((0..8).map(|i| format!("test-{i}")).collect()).unwrap());
        let threads: Vec<_> = (0..32)
            .map(|_| {
                let pool = Arc::clone(&pool);
                thread::spawn(move || pool.next_key().unwrap())
            })
            .collect();
        let leased: Vec<_> = threads
            .into_iter()
            .filter_map(|t| t.join().unwrap())
            .collect();
        assert_eq!(leased.len(), 8);
        assert_eq!(leased.iter().collect::<HashSet<_>>().len(), 8);
        assert_eq!(pool.counts().unwrap()["reserve"], 0);
    }
}
