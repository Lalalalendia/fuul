//! One real book execution, through the same sync and publication runner as the card.
use fuul_application_core::{
    browser_runtime::BrowserSession,
    rulate_publishing::{
        batch::{publish_batch, BatchOptions},
        sync::sync_toc,
        PublishClock, PublishPolicy, RulateBrowser,
    },
};
use fuul_storage_core::{
    project_store::{
        automation_queue::{review_book, BookSelection},
        ProjectStore,
    },
    Result,
};
use serde_json::Value;

pub(super) struct Outcome {
    pub summary: Value,
    pub complete: bool,
    pub published: u64,
}

pub(super) fn run(
    store: &mut ProjectStore,
    account: i64,
    book: &BookSelection,
    approved: &Value,
    browser: &mut BrowserSession,
    clock: &mut impl PublishClock,
    stop: &dyn Fn() -> bool,
    now: chrono::NaiveDateTime,
    progress: impl FnMut(usize, usize) -> Result<()>,
) -> Result<Outcome> {
    let scope = store.sync_scope(book.project, account)?;
    if approved["book"] != scope.book || approved["site_user"] != scope.site_user {
        return Err("auto-mode remote identity changed".into());
    }
    let mut page = RulateBrowser::new(browser.page()?, scope.book, scope.site_user, stop)?;
    // Read the complete current TOC; never release removed mappings automatically.
    sync_toc(store, &mut page, clock, &scope, now, false)?;
    let review = review_book(store, account, book)?;
    if review.summary != *approved {
        return Err("auto-mode review changed after remote sync".into());
    }
    if review.summary["phase"] == "complete" {
        return Ok(Outcome {
            summary: review.summary,
            complete: true,
            published: 0,
        });
    }
    let plan = review
        .plan
        .ok_or("book is not ready for automatic publication")?;
    let options = BatchOptions {
        timing: PublishPolicy {
            allow_gaps: false,
            delay_seconds: book.delay_seconds,
            spread_seconds: 0.0,
        },
        ads: store.review_publication_ads(account, book.project, book.ads)?,
    };
    if serde_json::to_value(&options.ads)? != approved["ads"] {
        return Err("auto-mode advertisement approval changed".into());
    }
    let result = publish_batch(
        store,
        plan,
        options,
        &mut page,
        clock,
        now,
        progress,
    )?;
    let after = review_book(store, account, book)?.summary;
    Ok(Outcome {
        complete: result["status"] == "FINISHED" && after["phase"] == "complete",
        published: result["published"].as_u64().unwrap_or(0),
        summary: after,
    })
}
