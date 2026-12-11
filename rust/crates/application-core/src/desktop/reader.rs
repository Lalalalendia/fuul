//! One read worker, one newest pending account, generation-checked delivery.
use super::projects::ProjectView;
use fuul_storage_core::project_store::desktop_read;
use serde_json::Value;
use std::{
    path::PathBuf,
    sync::Arc,
    thread::{self, JoinHandle},
};

type Rows = Result<Vec<Value>, String>;
type Reader = dyn Fn(i64) -> Rows + Send + Sync;

#[derive(Clone, Copy, Eq, PartialEq)]
struct Request {
    generation: u64,
    account: i64,
}

struct Active {
    request: Request,
    thread: JoinHandle<Rows>,
}

/// Own one instance on the eventual desktop event thread. No DB handles or
/// chapter bodies cross the worker boundary. poll joins only a finished read.
pub struct AccountProjectLoader {
    reader: Arc<Reader>,
    generation: u64,
    pending: Option<Request>,
    active: Option<Active>,
    view: ProjectView,
    error: Option<String>,
}

impl AccountProjectLoader {
    pub fn new(database: PathBuf) -> Self {
        Self::with_reader(move |account| {
            desktop_read::account_projects(&database, account).map_err(|e| e.to_string())
        })
    }

    fn with_reader(reader: impl Fn(i64) -> Rows + Send + Sync + 'static) -> Self {
        Self {
            reader: Arc::new(reader),
            generation: 0,
            pending: None,
            active: None,
            view: ProjectView::default(),
            error: None,
        }
    }

    pub fn view(&self) -> &ProjectView {
        &self.view
    }

    pub fn view_mut(&mut self) -> &mut ProjectView {
        &mut self.view
    }

    pub fn error(&self) -> Option<&str> {
        self.error.as_deref()
    }

    /// Includes a stale reader that must finish before the newest can start.
    pub fn busy(&self) -> bool {
        self.active.is_some() || self.pending.is_some()
    }

    /// None means no selection; zero is the legacy unassigned account.
    /// Clear the old table immediately, not after the new read completes.
    pub fn request(&mut self, account: Option<i64>) -> Result<(), String> {
        if account.is_some_and(|id| id < 0) {
            return Err("invalid account selection".into());
        }
        self.generation = self
            .generation
            .checked_add(1)
            .ok_or("account generation exhausted")?;
        self.view.switch(account);
        self.error = None;
        self.pending = account.map(|account| Request {
            generation: self.generation,
            account,
        });
        self.start_pending();
        Ok(())
    }

    fn start_pending(&mut self) {
        if self.active.is_some() {
            return;
        }
        let Some(request) = self.pending.take() else {
            return;
        };
        let reader = self.reader.clone();
        match thread::Builder::new()
            .name("fuul-account-projects".into())
            .spawn(move || reader(request.account))
        {
            Ok(thread) => self.active = Some(Active { request, thread }),
            Err(_) => self.error = Some("cannot start account project reader".into()),
        }
    }

    /// true means a result for the currently selected generation was applied
    /// (including an error); stale successes AND errors are discarded.
    pub fn poll(&mut self) -> bool {
        if !self.active.as_ref().is_some_and(|a| a.thread.is_finished()) {
            return false;
        }
        let Some(active) = self.active.take() else {
            return false;
        };
        let result = active
            .thread
            .join()
            .unwrap_or_else(|_| Err("account project reader panicked".into()));
        let current = active.request.generation == self.generation
            && self.view.account() == Some(active.request.account);
        if current {
            self.error = result
                .and_then(|rows| self.view.install(active.request.account, rows))
                .err();
        }
        self.start_pending();
        current
    }
}

impl Drop for AccountProjectLoader {
    fn drop(&mut self) {
        // Desktop shutdown must clear selection and poll until idle. Never
        // detach a reader; joining here is the final shutdown fallback.
        self.pending = None;
        if let Some(active) = self.active.take() {
            let _ = active.thread.join();
        }
    }
}

#[cfg(test)]
mod tests;
