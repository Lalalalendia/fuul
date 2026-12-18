//! One browser lifetime for catalog import, Rulate TOCs and source discovery.
//! Repeating the operation is safe; no absence-based deletion or publishing.
use fuul_application_core::{
    browser_runtime::WebDriver,
    desktop_job_wire::emit,
    rulate_publishing::{
        sync::{discover_source, sync_toc},
        PublishClock, RulateBrowser,
    },
};
use fuul_storage_core::{project_store::ProjectStore, Result};
use serde_json::{json, Value};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Stage {
    Toc,
    Sources,
}

impl Stage {
    fn name(self) -> &'static str {
        match self {
            Self::Toc => "rulate",
            Self::Sources => "sources",
        }
    }
}

#[derive(Default)]
struct Progress {
    tocs: usize,
    sources: usize,
    interrupted: Option<(i64, Stage)>,
    stopped: bool,
}

impl Progress {
    fn step(&mut self, stage: Stage) {
        match stage {
            Stage::Toc => self.tocs += 1,
            Stage::Sources => self.sources += 1,
        }
    }

    fn result(&self, total: usize, mut receipt: Value) -> Value {
        let status = match (self.interrupted, self.stopped) {
            (None, false) => "FINISHED",
            (_, true) => "STOPPED",
            _ => "REVIEW_REQUIRED",
        };
        receipt["mode"] = json!("account_rulate_sync");
        receipt["status"] = json!(status);
        receipt["total_projects"] = json!(total);
        receipt["toc_done"] = json!(self.tocs);
        receipt["sources_done"] = json!(self.sources);
        if let Some((project, stage)) = self.interrupted {
            receipt["failed_project"] = json!(project);
            receipt["failed_stage"] = json!(stage.name());
        }
        receipt
    }
}

fn run_steps(
    projects: &[i64],
    stop: &dyn Fn() -> bool,
    mut step: impl FnMut(i64, Stage, usize) -> Result<()>,
) -> Progress {
    let mut progress = Progress::default();
    for stage in [Stage::Toc, Stage::Sources] {
        for (index, &project) in projects.iter().enumerate() {
            if stop() || step(project, stage, index).is_err() {
                progress.interrupted = Some((project, stage));
                progress.stopped = stop();
                return progress;
            }
            progress.step(stage);
        }
    }
    progress
}

fn sync_book(
    store: &mut ProjectStore,
    page: &mut WebDriver,
    clock: &mut impl PublishClock,
    stop: &dyn Fn() -> bool,
    owner: (i64, i64),
    project_stage: (i64, Stage),
    now: chrono::NaiveDateTime,
) -> Result<()> {
    let (project, stage) = project_stage;
    let scope = store.sync_scope(project, owner.0)?;
    if scope.site_user != owner.1 {
        return Err("account binding changed".into());
    }
    let mut browser = RulateBrowser::new(page, scope.book, owner.1, stop)?;
    match stage {
        Stage::Toc => {
            sync_toc(store, &mut browser, clock, &scope, now, false)?;
        }
        Stage::Sources => {
            discover_source(store, &mut browser, clock, &scope)?;
        }
    }
    Ok(())
}

pub(super) fn sync(
    store: &mut ProjectStore,
    page: &mut WebDriver,
    clock: &mut impl PublishClock,
    stop: &dyn Fn() -> bool,
    owner: (i64, i64),
    now: chrono::NaiveDateTime,
    receipt: Value,
) -> Result<Value> {
    let projects = store.list_project_ids(Some(owner.0))?;
    let total = projects.len();
    let progress = run_steps(&projects, stop, |project, stage, index| {
        emit(&json!({"event":"account_sync_progress","account":owner.0,
            "stage":stage.name(),"project":project,"done":index,"total":total}))?;
        sync_book(store, page, clock, stop, owner, (project, stage), now)
    });
    Ok(progress.result(total, receipt))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    #[test]
    fn runs_both_stages_and_preserves_partial_counts() {
        let projects = [11, 12, 13];
        let mut visited = Vec::new();
        let progress = run_steps(&projects, &|| false, |id, stage, _| {
            visited.push((id, stage));
            if id == 12 && stage == Stage::Sources {
                return Err("fixture error".into());
            }
            Ok(())
        });
        let result = progress.result(3, json!({"added":2}));
        assert_eq!(result["status"], "REVIEW_REQUIRED");
        assert_eq!(result["toc_done"], 3);
        assert_eq!(result["sources_done"], 1);
        assert_eq!(result["failed_project"], 12);
        assert_eq!(result["added"], 2);
        assert_eq!(visited.len(), 5);
        let done = run_steps(&projects, &|| false, |_, _, _| Ok(()));
        assert_eq!(done.result(3, json!({}))["status"], "FINISHED");
    }

    #[test]
    fn cancellation_never_starts_another_step() {
        let calls = Cell::new(0);
        let progress = run_steps(&[11, 12], &|| calls.get() > 0, |_, _, _| {
            calls.set(calls.get() + 1);
            Ok(())
        });
        assert_eq!(calls.get(), 1);
        let result = progress.result(2, json!({}));
        assert_eq!(result["status"], "STOPPED");
        assert_eq!(result["toc_done"], 1);
        assert_eq!(result["sources_done"], 0);
    }
}
