//! Resume a bounded sequence of books, pausing at the first unmet prerequisite.
use super::{book, journal};
use fuul_application_core::{
    browser_runtime::BrowserSession, desktop_job_wire::emit, rulate_publishing::PublishClock,
};
use fuul_storage_core::{
    project_store::{automation_queue::QueueState, ProjectStore},
    Result,
};
use serde_json::{json, Value};

pub(super) fn actionable(row: &Value) -> bool {
    matches!(row["phase"].as_str(), Some("publish" | "complete"))
}

pub(super) struct Report {
    pub completed: usize,
    pub published: u64,
    pub stage: String,
}

impl Report {
    pub(super) fn new(stage: &str) -> Self {
        Self {
            completed: 0,
            published: 0,
            stage: stage.into(),
        }
    }

    fn progress(
        &mut self,
        saved: &mut usize,
        done: usize,
        total: usize,
        pending: usize,
    ) -> Result<()> {
        if done != *saved + 1 || total != pending || done > total {
            return Err("invalid confirmed auto-mode progress".into());
        }
        *saved = done;
        self.published += 1;
        Ok(())
    }

    /// Retain the already observed durable receipts even when the operation
    /// or browser shutdown fails. Failure never authorizes another send.
    pub(super) fn confirmed_close(&mut self, result: Result<()>) -> bool {
        if result.is_err() {
            self.stage = "review_required".into();
            false
        } else {
            true
        }
    }
}

pub(super) fn run(
    store: &mut ProjectStore,
    state: &QueueState,
    review: &Value,
    browser: &mut BrowserSession,
    clock: &mut impl PublishClock,
    stop: &dyn Fn() -> bool,
    now: chrono::NaiveDateTime,
    report: &mut Report,
) -> Result<()> {
    let rows = review["books"].as_array().ok_or("missing approved books")?;
    for (offset, book) in state.request.books.iter().enumerate() {
        let row = &rows[offset];
        if clock.stopped() {
            report.stage = "stopped".into();
            break;
        }
        if !actionable(row) {
            report.stage = row["phase"].as_str().unwrap_or("review_required").into();
            journal::checkpoint(store, state.id, book.project, &report.stage, "paused", 0)?;
            break;
        }
        journal::checkpoint(
            store,
            state.id,
            book.project,
            "rulate_sync_running",
            "running",
            book.first,
        )?;
        emit(
            &json!({"event":"auto_book","run":state.id,"project":book.project,
            "position":offset+1,"total":rows.len()}),
        )?;
        let pending = row["pending"]
            .as_array()
            .ok_or("missing approved pending chapters")?
            .len();
        let mut saved = 0;
        let outcome = book::run(
            store,
            state.request.account,
            book,
            row,
            browser,
            clock,
            stop,
            now,
            |done, total| {
                report.progress(&mut saved, done, total, pending)?;
                emit(&json!({"event":"auto_progress","run":state.id,
                "project":book.project,"done":done,"total":total}))
            },
        )?;
        if outcome.published != saved as u64 {
            return Err("auto-mode publication receipt count changed".into());
        }
        let cursor = journal::advance(store, book, &outcome.summary)?;
        if !outcome.complete {
            report.stage = if clock.stopped() {
                "stopped"
            } else {
                "review_required"
            }
            .into();
            journal::checkpoint(
                store,
                state.id,
                book.project,
                &report.stage,
                "paused",
                cursor,
            )?;
            break;
        }
        journal::checkpoint(
            store,
            state.id,
            book.project,
            "project_completed",
            "running",
            cursor,
        )?;
        report.completed += 1;
        emit(
            &json!({"event":"auto_book_done","run":state.id,"project":book.project,
            "position":offset+1,"total":rows.len()}),
        )?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn failure_in_later_book_preserves_observed_publication_receipts() {
        let mut report = Report::new("completed");
        let mut first = 0;
        report.progress(&mut first, 1, 2, 2).unwrap();
        report.progress(&mut first, 2, 2, 2).unwrap();
        report.completed += 1;
        let mut second = 0;
        report.progress(&mut second, 1, 3, 3).unwrap();
        assert!(report.progress(&mut second, 1, 3, 3).is_err());
        assert!(report.progress(&mut second, 2, 4, 3).is_err());
        report.progress(&mut second, 2, 3, 3).unwrap();
        assert!(!report.confirmed_close(Err("worker or browser failed".into())));
        assert_eq!(report.completed, 1);
        assert_eq!(report.published, 4);
        assert_eq!(report.stage, "review_required");
    }

    #[test]
    fn verified_close_preserves_completed_report() {
        let mut report = Report::new("completed");
        assert!(report.confirmed_close(Ok(())));
        assert_eq!(report.published, 0);
        assert_eq!(report.stage, "completed");
    }
}

