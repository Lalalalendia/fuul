//! Single-use session supervisor; terminal report only after every join.
use super::{
    control::SessionControl,
    glossary::{GlossaryDriver, GlossarySettings},
    project::{config::ProjectSettings, ProjectDriver},
    snapshot::{wall_time, RuntimeConfig, Target},
    worker::{execute, WorkerDriver, WorkerExit},
};
use crate::{
    session::Session,
    types::{Error, Result},
};
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};
use std::{collections::HashMap, sync::Arc};
use tokio::{
    task::{Id, JoinSet},
    time::{Instant, MissedTickBehavior},
};

pub struct SessionRuntime {
    session: Arc<Session>,
    queue: Arc<Queue>,
    control: SessionControl,
    target: Target,
}

struct Running {
    jobs: JoinSet<Result<WorkerExit>>,
    owners: HashMap<Id, String>,
    launched: u64,
    peak: usize,
    next_launch: Instant,
    next_save: Instant,
    saved: u64,
    idle_revision: Option<u64>,
    end: Option<&'static str>,
}

impl Running {
    fn new(saved: u64) -> Self {
        Self {
            jobs: JoinSet::new(),
            owners: HashMap::new(),
            launched: 0,
            peak: 0,
            next_launch: Instant::now(),
            next_save: Instant::now(),
            saved,
            idle_revision: None,
            end: None,
        }
    }

    fn stop(&mut self, control: &SessionControl, reason: &'static str) {
        if self.end.is_none() {
            self.end = Some(reason);
        }
        control.drain();
    }
}

fn auxiliary_ready(queue: &Queue, driver: &impl WorkerDriver) -> Result<bool> {
    if !driver.has_auxiliary_work() {
        return Ok(false);
    }
    let view = queue.recovery_view(false).map_err(|_| Error::Storage)?;
    Ok(view["primary_active"] != true)
}

fn executable(queue: &Queue, driver: &impl WorkerDriver) -> Result<bool> {
    let view = queue.recovery_view(false).map_err(|_| Error::Storage)?;
    Ok(view["executable"] == true
        || (driver.has_auxiliary_work() && view["primary_active"] != true))
}

fn nonterminal(counts: &Value) -> bool {
    counts.as_object().is_none_or(|rows| {
        rows.iter().any(|(status, count)| {
            !matches!(status.as_str(), "completed" | "failed") && count.as_i64().unwrap_or(1) > 0
        })
    })
}

fn outcome(work: &Value) -> &'static str {
    if nonterminal(&work["tasks"]) || nonterminal(&work["debts"]) {
        "UNFINISHED_WORK"
    } else if work["retained_completed_chunks"].as_i64().unwrap_or(0) > 0 {
        "LOCAL_ASSEMBLY_PENDING"
    } else if work["tasks"]["failed"].as_i64().unwrap_or(0) > 0
        || work["debts"]["failed"].as_i64().unwrap_or(0) > 0
    {
        "EXECUTION_FINISHED_WITH_FAILURES"
    } else {
        "EXECUTION_FINISHED"
    }
}

impl SessionRuntime {
    /// Fresh run refuses an existing snapshot. Resume explicitly restores
    /// and validates the original snapshot, including active work rescue.
    pub fn fresh(session: Session, queue: Queue, config: RuntimeConfig) -> Result<Self> {
        let target = Target::new(config, false)?;
        Ok(Self::build(session, queue, target))
    }

    pub fn resume(session: Session, config: RuntimeConfig) -> Result<Self> {
        let target = Target::new(config, true)?;
        let queue = target.restore()?;
        Ok(Self::build(session, queue, target))
    }

    fn build(session: Session, queue: Queue, target: Target) -> Self {
        Self {
            session: Arc::new(session),
            queue: Arc::new(queue),
            control: SessionControl::default(),
            target,
        }
    }

    pub fn control(&self) -> SessionControl {
        self.control.clone()
    }

    /// Only one launch per ramp interval, bounded by configured slots and
    /// exclusive usable keys. No key is placed in report or task identity.
    fn launch<D: WorkerDriver>(&self, state: &mut Running, driver: &Arc<D>) -> Result<()> {
        let config = &self.target.config;
        if state.jobs.len() >= config.max_workers.max(1)
            || Instant::now() < state.next_launch
            || !self.session.pool.has_idle().map_err(|_| Error::Admission)?
        {
            return Ok(());
        }
        state.launched = state
            .launched
            .checked_add(1)
            .ok_or(Error::InvalidConfiguration)?;
        let worker = format!("{}-worker-{}", config.session_id, state.launched);
        let handle = state.jobs.spawn(execute(
            self.session.clone(),
            self.queue.clone(),
            self.control.clone(),
            driver.clone(),
            worker.clone(),
        ));
        state.owners.insert(handle.id(), worker);
        state.peak = state.peak.max(state.jobs.len());
        state.next_launch = Instant::now() + config.ramp_up;
        Ok(())
    }

    async fn save_if_due(&self, state: &mut Running) -> Result<()> {
        if Instant::now() >= state.next_save {
            if self.queue.revision() != state.saved {
                state.saved = self.target.save(self.queue.clone()).await?;
            }
            state.next_save = Instant::now() + self.target.config.snapshot_interval;
        }
        Ok(())
    }

    fn finish_if_idle(&self, state: &mut Running, driver: &impl WorkerDriver) -> Result<bool> {
        if state.jobs.is_empty() && !executable(&self.queue, driver)? {
            self.target.schedule(&self.queue)?;
            if !executable(&self.queue, driver)? {
                let work = self.queue.session_work().map_err(|_| Error::Storage)?;
                state.stop(&self.control, outcome(&work));
                return Ok(true);
            }
        }
        Ok(false)
    }

    async fn tick<D: WorkerDriver>(&self, state: &mut Running, driver: &Arc<D>) -> Result<()> {
        if self.control.cancelled() {
            state.stop(&self.control, "CANCELLED");
        } else if self.control.draining() && state.end.is_none() {
            state.stop(&self.control, "DRAINED");
        }
        if state.end.is_some() {
            return Ok(());
        }
        self.save_if_due(state).await?;
        if self.finish_if_idle(state, driver.as_ref())? {
            return Ok(());
        }
        if !executable(&self.queue, driver.as_ref())? {
            return Ok(());
        }
        if state.jobs.is_empty() && !self.session.pool.has_idle().map_err(|_| Error::Admission)? {
            state.stop(&self.control, "NO_USABLE_KEYS");
            return Ok(());
        }
        if state.idle_revision == Some(self.queue.revision())
            && !auxiliary_ready(&self.queue, driver.as_ref())?
        {
            if state.jobs.is_empty() {
                state.stop(&self.control, "WORKER_BLOCKED");
            }
            return Ok(());
        }
        self.launch(state, driver)
    }

    fn joined(
        &self,
        state: &mut Running,
        join: std::result::Result<(Id, Result<WorkerExit>), tokio::task::JoinError>,
    ) {
        let (id, exit) = match join {
            Ok((id, exit)) => (id, exit),
            Err(error) => (error.id(), Err(Error::Admission)),
        };
        let Some(worker) = state.owners.remove(&id) else {
            state.stop(&self.control, "WORKER_FAILED");
            return;
        };
        // Redundant on normal exit; required after panic or aborted future.
        let rescued =
            wall_time().and_then(|now| self.queue.rescue(&worker, now).map_err(|_| Error::Storage));
        if rescued.is_err() {
            state.stop(&self.control, "LOCAL_STORAGE_BLOCKED");
            return;
        }
        match exit {
            Ok(WorkerExit::Idle) => state.idle_revision = Some(self.queue.revision()),
            Ok(WorkerExit::Retire) => state.idle_revision = None,
            Ok(WorkerExit::Blocked) => state.stop(&self.control, "WORKER_BLOCKED"),
            Ok(WorkerExit::CancelSession) => {
                self.control.cancel();
                state.stop(&self.control, "CANCELLED");
            }
            Err(_) => state.stop(&self.control, "WORKER_FAILED"),
        }
    }

    /// Glossary sessions are isolated from chapter translation and repair.
    /// Return the effective canonical rows; explicit project promotion is
    /// a separate application operation.
    pub async fn run_glossary(self, settings: GlossarySettings) -> Result<Value> {
        if self.target.config.continue_repairs {
            return Err(Error::InvalidConfiguration);
        }
        let driver = GlossaryDriver::new(&self.target.config, settings, &self.queue)?;
        let mode = driver.mode().to_owned();
        let queue = self.queue.clone();
        let mut report = self.run(Arc::new(driver)).await?;
        report["canonical_glossary"] = json!(queue
            .glossary_rows(&mode, false)
            .map_err(|_| Error::Storage)?);
        Ok(report)
    }

    /// Connect the actual project dispatcher to this runtime. The runtime
    /// itself supplies the sole project and EPUB identity.
    pub async fn run_project(self, settings: ProjectSettings) -> Result<Value> {
        let driver = ProjectDriver::new(&self.target.config, settings)?;
        self.run(Arc::new(driver)).await
    }

    /// Consume the runtime once. Driver is responsible for serial processor
    /// steps, debt admission and respecting the stop signals. Do not drop the
    /// run future to request a normal stop: use SessionControl and await it.
    pub async fn run<D: WorkerDriver>(self, driver: Arc<D>) -> Result<Value> {
        self.target.schedule(&self.queue)?;
        let saved = self.target.save(self.queue.clone()).await?;
        let mut state = Running::new(saved);
        let mut ticker = tokio::time::interval(self.target.config.monitor);
        ticker.set_missed_tick_behavior(MissedTickBehavior::Delay);
        while state.end.is_none() || !state.jobs.is_empty() {
            tokio::select! {
                result=state.jobs.join_next_with_id(),if !state.jobs.is_empty()=>{
                    if let Some(join)=result {self.joined(&mut state,join);}
                }
                _=ticker.tick()=>{
                    if self.tick(&mut state,&driver).await.is_err() {
                        state.stop(&self.control,"LOCAL_STORAGE_BLOCKED");
                    }
                }
            }
        }
        let local = driver.finish(&self.queue);
        let saved = self.target.save(self.queue.clone()).await.is_ok();
        let work = self.queue.session_work().map_err(|_| Error::Storage)?;
        if local.is_err() {
            state.end = Some("LOCAL_STORAGE_BLOCKED");
        } else if matches!(
            state.end,
            Some(
                "EXECUTION_FINISHED"
                    | "EXECUTION_FINISHED_WITH_FAILURES"
                    | "LOCAL_ASSEMBLY_PENDING"
                    | "UNFINISHED_WORK"
            )
        ) {
            state.end = Some(outcome(&work));
        }
        let pending = self.target.pending_repairs()?;
        Ok(
            json!({"status":if saved {state.end.unwrap_or("WORKER_FAILED")}else{"SNAPSHOT_FAILED"},
            "execution_status":state.end,"snapshot_saved":saved,"workers_started":state.launched,
            "peak_workers":state.peak,"active_workers":state.jobs.len(),"work":work,
            "pending_repair_candidates":pending,"driver_report":driver.report()}),
        )
    }
}

#[cfg(test)]
mod tests;
