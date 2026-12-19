//! One browser lifetime for catalog import, Rulate TOCs and source discovery.
//! Repeating the operation is safe; no absence-based deletion or publishing.
#[path = "full/originals.rs"]
mod originals;
#[path = "full/statistics.rs"]
mod statistics;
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
    SourceToc,
    Stats,
}

impl Stage {
    fn name(self) -> &'static str {
        match self {
            Self::Toc => "rulate",
            Self::Sources => "sources",
            Self::SourceToc => "source_toc",
            Self::Stats => "stats",
        }
    }
}

#[derive(Default)]
struct Progress {
    tocs: usize,
    sources: usize,
    source_projects: usize,
    stats: usize,
    interrupted: Option<(i64, Stage)>,
    stopped: bool,
}

impl Progress {
    fn step(&mut self, stage: Stage) {
        match stage {
            Stage::Toc => self.tocs += 1,
            Stage::Sources => self.sources += 1,
            Stage::SourceToc => self.source_projects += 1,
            Stage::Stats => self.stats += 1,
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
        receipt["source_projects_done"] = json!(self.source_projects);
        receipt["stats_done"] = json!(self.stats);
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
    for stage in [Stage::Toc, Stage::Sources, Stage::SourceToc, Stage::Stats] {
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
        Stage::SourceToc | Stage::Stats => return Err("stage requires a separate reader".into()),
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
    let mut originals = originals::Totals::default();
    let mut stat_rows = 0usize;
    let progress = run_steps(&projects, stop, |project, stage, index| {
        emit(&json!({"event":"account_sync_progress","account":owner.0,
            "stage":stage.name(),"project":project,"done":index,"total":total}))?;
        match stage {
            Stage::SourceToc => {
                originals::sync_project(store, clock, owner, project, &mut originals)
            }
            Stage::Stats => {
                let scope = store.sync_scope(project, owner.0)?;
                if scope.site_user != owner.1 {
                    return Err("statistics account binding changed".into());
                }
                stat_rows += statistics::sync(store, page, clock, &scope)?;
                Ok(())
            }
            _ => sync_book(store, page, clock, stop, owner, (project, stage), now),
        }
    });
    let mut result = progress.result(total, receipt);
    result["originals"] = originals.receipt();
    result["stats_rows"] = json!(stat_rows);
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    #[test]
    fn runs_stages_and_preserves_partial_counts() {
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
        let result = done.result(3, json!({}));
        assert_eq!(result["status"], "FINISHED");
        assert_eq!(result["source_projects_done"], 3);
        assert_eq!(result["stats_done"], 3);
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
