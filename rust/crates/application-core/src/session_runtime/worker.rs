//! One runtime-owned worker future and exclusive key lease.
use super::{control::SessionControl, snapshot::wall_time};

pub(super) mod service_retry;
use crate::{
    session::{KeyLease, Session},
    types::{Error, Result},
};
use fuul_storage_core::queue::Queue;
use std::{future::Future, sync::Arc};

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum WorkerExit {
    /// Driver found no eligible work; no claim may be left in progress.
    Idle,
    /// Key is exhausted or paused; allow a replacement using a spare key.
    Retire,
    /// Local error, unported task or unsupported recovery needs attention.
    Blocked,
    CancelSession,
}

pub struct WorkerContext<'a> {
    pub worker_id: &'a str,
    pub lease: &'a KeyLease<'a>,
    pub queue: &'a Queue,
    pub control: &'a SessionControl,
}

/// The concrete task/debt dispatcher supplies this loop. Driver must use
/// the runtime's generation ID and signals for every claim and request.
pub trait WorkerDriver: Send + Sync + 'static {
    fn run<'a>(
        &'a self,
        context: WorkerContext<'a>,
    ) -> impl Future<Output = Result<WorkerExit>> + Send + 'a;

    /// Local terminal assembly/report work, after all futures have joined.
    fn finish(&self, _queue: &Queue) -> Result<()> {
        Ok(())
    }

    /// Service-only backlog may run even when the translation queue is empty.
    fn has_auxiliary_work(&self) -> bool {
        false
    }

    /// Auxiliary quality outcome, separate from translation task completion.
    fn report(&self) -> serde_json::Value {
        serde_json::Value::Null
    }
}

struct Rescue<'a> {
    queue: &'a Queue,
    worker: &'a str,
    armed: bool,
}

impl Rescue<'_> {
    fn finish(&mut self) -> Result<(usize, usize)> {
        let rescued = self
            .queue
            .rescue(self.worker, wall_time()?)
            .map_err(|_| Error::Storage)?;
        self.armed = false;
        Ok(rescued)
    }
}

impl Drop for Rescue<'_> {
    fn drop(&mut self) {
        if self.armed {
            if let Ok(now) = wall_time() {
                let _ = self.queue.rescue(self.worker, now);
            }
        }
    }
}

pub(super) async fn execute<D: WorkerDriver>(
    session: Arc<Session>,
    queue: Arc<Queue>,
    control: SessionControl,
    driver: Arc<D>,
    worker: String,
) -> Result<WorkerExit> {
    if control.draining() || control.cancelled() {
        return Ok(WorkerExit::Idle);
    }
    let Some(lease) = session.lease_key()? else {
        return Ok(WorkerExit::Idle);
    };
    let mut rescue = Rescue {
        queue: &queue,
        worker: &worker,
        armed: true,
    };
    let exit = driver
        .run(WorkerContext {
            worker_id: &worker,
            lease: &lease,
            queue: &queue,
            control: &control,
        })
        .await;
    let rescued = rescue.finish()?;
    let exit = exit?;
    if control.draining() || control.cancelled() {
        return Ok(exit);
    }
    // A worker returning Idle with outstanding claims is not successful.
    // Avoid an endless restart/rescue loop.
    if exit == WorkerExit::Idle && rescued != (0, 0) {
        return Ok(WorkerExit::Blocked);
    }
    if exit == WorkerExit::Retire
        && session
            .pool
            .check(&lease.key)
            .map_err(|_| Error::Admission)?
    {
        return Ok(WorkerExit::Blocked);
    }
    Ok(exit)
}
