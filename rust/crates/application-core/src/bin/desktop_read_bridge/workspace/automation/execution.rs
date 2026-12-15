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
}

pub(super) fn run(
    store: &mut ProjectStore,
    state: &QueueState,
    review: &Value,
    browser: &mut BrowserSession,
    clock: &mut impl PublishClock,
    stop: &dyn Fn() -> bool,
    now: chrono::NaiveDateTime,
) -> Result<Report> {
    let rows = review["books"].as_array().ok_or("missing approved books")?;
    let mut report = Report::new("completed");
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
                emit(&json!({"event":"auto_progress","run":state.id,
                "project":book.project,"done":done,"total":total}))
            },
        )?;
        report.published += outcome.published;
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
        report.completed += 1;
        journal::checkpoint(
            store,
            state.id,
            book.project,
            "project_completed",
            "running",
            cursor,
        )?;
        emit(
            &json!({"event":"auto_book_done","run":state.id,"project":book.project,
            "position":offset+1,"total":rows.len()}),
        )?;
    }
    Ok(report)
}
