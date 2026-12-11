//! GUI-facing worker slot: synchronous browser and database stay off the UI thread.
mod dispatch;
mod journal;
mod model;
mod trace;
mod visible;

pub use model::{
    BoostyOperation, BoostyVisibleEnd, BoostyWorkerEvent, BoostyWorkerOutcome, BoostyWorkerRequest,
};

use crate::boosty_publishing::controller::BoostyStopSignal;
use chrono::NaiveDateTime;
use std::{
    sync::mpsc::{self, Receiver, Sender},
    thread::{self, JoinHandle},
};

type Result<T> = std::result::Result<T, String>;

struct Active {
    stop: BoostyStopSignal,
    events: Receiver<BoostyWorkerEvent>,
    thread: JoinHandle<Result<BoostyWorkerOutcome>>,
}

/// One instance shared by all Boosty planner/manager windows. The application
/// owns the exclusive offline data profile; browser locks remain a second
/// independent guard. All worker results must be consumed before a new start.
#[derive(Default)]
pub struct BoostyWorker {
    active: Option<Active>,
}

impl BoostyWorker {
    pub fn is_running(&self) -> bool {
        self.active.is_some()
    }

    /// The caller supplies the same local calendar clock as Chromium.
    /// No browser or DB is opened on the calling thread.
    pub fn start(
        &mut self,
        request: BoostyWorkerRequest,
        local_now: impl Fn() -> NaiveDateTime + Send + 'static,
    ) -> Result<()> {
        self.start_task(move |stop, events| dispatch::run(request, local_now, stop, &events))
    }

    fn start_task(
        &mut self,
        job: impl FnOnce(BoostyStopSignal, Sender<BoostyWorkerEvent>) -> Result<BoostyWorkerOutcome>
            + Send
            + 'static,
    ) -> Result<()> {
        if self.active.is_some() {
            return Err("another Boosty operation is still active".into());
        }
        let stop = BoostyStopSignal::default();
        let worker_stop = stop.clone();
        let (sender, events) = mpsc::channel();
        let thread = thread::Builder::new()
            .name("fuul-boosty-worker".into())
            .spawn(move || job(worker_stop, sender))
            .map_err(|_| "cannot start Boosty worker")?;
        self.active = Some(Active {
            stop,
            events,
            thread,
        });
        Ok(())
    }

    /// Cooperative cancellation: a pending remote receipt must still settle.
    pub fn request_stop(&self) -> bool {
        let Some(active) = &self.active else {
            return false;
        };
        active.stop.request_stop();
        true
    }

    /// Drain progress first, then emit exactly one terminal event. This never
    /// waits for an active worker or joins an unfinished thread.
    pub fn poll(&mut self) -> Option<BoostyWorkerEvent> {
        let active = self.active.as_ref()?;
        if let Ok(event) = active.events.try_recv() {
            return Some(event);
        }
        if !active.thread.is_finished() {
            return None;
        }
        // A final progress event may have raced the first receive.
        if let Ok(event) = active.events.try_recv() {
            return Some(event);
        }
        let active = self.active.take()?;
        let result = active
            .thread
            .join()
            .unwrap_or_else(|_| Err("Boosty worker panicked; reconcile any active claim".into()));
        Some(BoostyWorkerEvent::Finished(result))
    }
}

impl Drop for BoostyWorker {
    fn drop(&mut self) {
        // Do not detach a worker that still owns a browser or claim. The GUI
        // should request_stop and poll until Finished before destroying this
        // slot. Blocking join here is the final application-shutdown fallback.
        if let Some(active) = self.active.take() {
            active.stop.request_stop();
            let _ = active.thread.join();
        }
    }
}

#[cfg(test)]
mod tests;
