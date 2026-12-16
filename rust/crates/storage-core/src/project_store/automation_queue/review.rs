//! Reconstruct authoritative local prerequisites; only the real publisher can
//! settle new remote receipts. Ambiguous IDs always require separate recovery.
use super::model::{working_text, BookSelection, QueueRequest};
use crate::{
    project_store::{
        base::{query, ProjectStore},
        publication_review::RulateReviewRequest,
        publishing::{ChapterSelection, PublicationPlan},
    },
    Result,
};
use fuul_source_core::chapter_context::sha;
use rusqlite::params;
use serde_json::{json, Value};

pub struct BookReview {
    pub summary: Value,
    pub plan: Option<PublicationPlan>,
}

fn present(row: &Value, field: &str) -> bool {
    row[field].as_str().is_some_and(|s| !s.trim().is_empty())
}

fn confirmed(
    store: &ProjectStore,
    book: &BookSelection,
    row: &Value,
    book_id: i64,
    index: i64,
) -> Result<Option<i64>> {
    let remote = row["rulate_chapter_id"].as_i64().unwrap_or(0);
    if row["publish_status"] != "published" || remote <= 0 {
        return Ok(None);
    }
    let links = query(
        &store.conn,
        "SELECT source_chapter_index,rulate_chapter_id FROM source_rulate_links
         WHERE project_id=?1 AND project_source_id=?2
         AND (source_chapter_index=?3 OR rulate_chapter_id=?4)",
        params![book.project, book.source, index, remote],
    )?;
    if links.len() != 1
        || links[0]["source_chapter_index"] != index
        || links[0]["rulate_chapter_id"] != remote
    {
        return Ok(None);
    }
    let rows = query(
        &store.conn,
        "SELECT chapter_url FROM rulate_chapters WHERE project_id=? AND rulate_chapter_id=?",
        params![book.project, remote],
    )?;
    let expected = format!("https://tl.rulate.ru/book/{book_id}/{remote}");
    Ok((rows.len() == 1 && rows[0]["chapter_url"] == expected).then_some(remote))
}

fn ambiguous(row: &Value) -> bool {
    matches!(
        row["publish_status"].as_str(),
        Some("published" | "publishing")
    ) || row["rulate_chapter_id"].as_i64().unwrap_or(0) > 0
        || row["publish_error"]
            .as_str()
            .is_some_and(|error| error.starts_with("RULATE_CREATE_UNCERTAIN"))
        || row["translation_status"] == "translating"
}

#[derive(Default)]
struct State {
    confirmed: Vec<Value>,
    source: Vec<i64>,
    translation: Vec<i64>,
    review: Vec<i64>,
    ready: Vec<ChapterSelection>,
    source_revisions: Vec<Value>,
}

fn inspect(
    store: &ProjectStore,
    book: &BookSelection,
    book_id: i64,
    toc_count: i64,
) -> Result<State> {
    let mut state = State::default();
    for index in book.first..=book.last {
        let row = store.get_chapter(book.source, index)?;
        state
            .source_revisions
            .push(json!([index, sha(working_text(&row))]));
        if let Some(remote) = confirmed(store, book, &row, book_id, index)? {
            state.confirmed.push(json!({"index":index,"remote":remote}));
        } else if ambiguous(&row) {
            state.review.push(index);
        } else if row.is_null() {
            state.source.push(index);
        } else if index > toc_count
            || row["parse_status"] != "saved"
            || working_text(&row).trim().is_empty()
        {
            // The append-only collector cannot repair an existing damaged row.
            state.review.push(index);
        } else if !matches!(
            row["translation_status"].as_str(),
            Some("translated" | "edited")
        ) || !present(&row, "translated_text")
        {
            state.translation.push(index);
        } else {
            state.ready.push(ChapterSelection {
                index,
                paid: book.paid,
                delayed: book.delayed,
            });
        }
    }
    Ok(state)
}

fn phase(state: &State, book: &BookSelection, count: i64) -> &'static str {
    if !state.review.is_empty() {
        "review_required"
    } else if book.last > count {
        "source_scan"
    } else if !state.source.is_empty() {
        "source_parse"
    } else if !state.translation.is_empty() {
        "translation"
    } else if state.ready.is_empty() {
        "complete"
    } else {
        "publish"
    }
}

pub fn review_book(store: &ProjectStore, account: i64, book: &BookSelection) -> Result<BookReview> {
    let project = store.get_project(book.project)?;
    let source = store.get_source(book.source)?;
    let scope = store.sync_scope(book.project, account)?;
    if project["account_id"] != account
        || project["lifecycle_status"] != "active"
        || source["project_id"] != book.project
    {
        return Err("inactive or foreign auto-mode project/source".into());
    }
    let count = source["toc_count"].as_i64().unwrap_or(0);
    let state = inspect(store, book, scope.book, count)?;
    let phase = phase(&state, book, count);
    let mut summary = json!({
        "project":book.project,"source":book.source,"book":scope.book,
        "site_user":scope.site_user,"title":project["title_ru"],"toc_count":count,
        "phase":phase,"confirmed":state.confirmed,"missing_source":state.source,
        "source_revision":sha(&json!(state.source_revisions).to_string()),
        "missing_translation":state.translation,"needs_review":state.review,
        "pending":state.ready.iter().map(|item| item.index).collect::<Vec<_>>(),
        "publication_fingerprint":Value::Null,"ads":Value::Null
    });
    let plan = if phase == "publish" {
        let selection = RulateReviewRequest {
            account,
            project: book.project,
            source: book.source,
            chapters: state.ready,
            allow_gaps: false,
            delay_seconds: book.delay_seconds,
            spread_seconds: 0.0,
            ads: book.ads,
        };
        match store.review_rulate(&selection) {
            Ok((plan, review)) if review.ready && plan.items.len() == selection.chapters.len() => {
                summary["publication_fingerprint"] = json!(review.fingerprint);
                summary["ads"] = review.summary["ads"].clone();
                Some(plan)
            }
            _ => {
                summary["phase"] = json!("review_required");
                None
            }
        }
    } else {
        None
    };
    Ok(BookReview { summary, plan })
}

pub fn review_queue(store: &ProjectStore, request: &QueueRequest) -> Result<Value> {
    request.validate()?;
    let mut books = Vec::new();
    for book in &request.books {
        books.push(review_book(store, request.account, book)?.summary);
    }
    let fingerprint = sha(&json!(["FUUL_NATIVE_AUTOMATION_V1", request, books]).to_string());
    Ok(json!({"request":request,"books":books,"fingerprint":fingerprint}))
}
