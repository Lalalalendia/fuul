//! Stop on denied/ambiguous reads; never retry or skip to another website.
use super::{
    queue,
    review::{book, reviewed, Request},
};
use fuul_application_core::{
    desktop_job_wire::{acknowledge, emit},
    public_source_collection::{Book, Reader},
};
use fuul_storage_core::{
    project_store::{fixture_write::FixtureWriteSession, workspace_exchange::Scope},
    Result,
};
use serde_json::{json, Value};
use std::{collections::BTreeSet, path::Path, time::SystemTime};

pub(super) fn validate(req: &Request) -> Result<()> {
    let indexes = req.indexes.iter().copied().collect::<BTreeSet<_>>();
    if req.consent != "COLLECT_APPROVED_PUBLIC_SOURCE"
        || req.expected.len() != 64
        || !req.expected.bytes().all(|b| b.is_ascii_hexdigit())
        || indexes.is_empty()
        || indexes.len() > 32
        || indexes.len() != req.indexes.len()
        || indexes.iter().any(|i| *i <= 0)
    {
        return Err("invalid approved public source request".into());
    }
    Ok(())
}

fn diagnostic(error: &str) -> String {
    error.chars().take(1000).collect()
}

pub(super) async fn capture(
    book: Book,
    before: &Value,
    req: &Request,
) -> Result<(Vec<Value>, Vec<Value>, bool, String)> {
    let mut reader = match Reader::with_driver(book, req.browser_driver.clone()) {
        Ok(reader) => reader,
        Err(error) => return Ok((vec![], vec![], false, diagnostic(&error.to_string()))),
    };
    let toc = match reader.toc().await {
        Ok(toc) => toc,
        Err(error) => return Ok((vec![], vec![], false, diagnostic(&error.to_string()))),
    };
    let review = match reviewed(before, &toc) {
        Ok(review) => review,
        Err(error) => return Ok((toc, vec![], false, diagnostic(&error.to_string()))),
    };
    let missing = review["missing"]
        .as_array()
        .ok_or("missing catalog review")?;
    if review["fingerprint"] != req.expected
        || req.indexes.iter().any(|i| !missing.contains(&json!(i)))
    {
        return Ok((
            toc,
            vec![],
            false,
            "public catalog or local chapter indices changed; review again".into(),
        ));
    }
    let mut captured = Vec::new();
    let mut indexes = req.indexes.clone();
    indexes.sort_unstable();
    for index in indexes {
        let entry = toc
            .get(index as usize - 1)
            .ok_or("missing approved chapter")?;
        let page = match reader.chapter(entry).await {
            Ok(page) => page,
            Err(error) => return Ok((toc, captured, false, diagnostic(&error.to_string()))),
        };
        if page.text.len() > 2 * 1024 * 1024 {
            return Ok((toc, captured, false, "chapter exceeds storage limit".into()));
        }
        captured.push(json!({"index":index,"url":entry["url"],"text":page.text}));
        if !acknowledge("source_capture", captured.len(), req.indexes.len())? {
            return Ok((toc, captured, true, String::new()));
        }
    }
    Ok((toc, captured, false, String::new()))
}

fn terminal(scope: Scope, status: &str, total: usize, result: Value) -> Result<()> {
    emit(
        &json!({"event":"source_finished","status":status,"source":scope.source,
        "total":total,"result":result,"worker_closed":true}),
    )
}

fn admit_queue(
    root: &Path,
    store: &fuul_storage_core::project_store::ProjectStore,
    scope: Scope,
    req: &Request,
) -> Result<()> {
    if let Some(approval) = &req.queue {
        let authorized = queue::locked(root, store, scope, approval)?;
        if !authorized.starts_with(&req.indexes) {
            return Err(
                "source collection must use an approved prefix of missing queue chapters".into(),
            );
        }
    }
    Ok(())
}

fn approved_book(before: &Value, req: &Request) -> Result<Book> {
    let book = book(before)?;
    if req.queue.is_some() && book.requires_manual_collection() {
        return Err("source requires manual collection".into());
    }
    Ok(book)
}

pub(super) fn collect(root: &Path, scope: Scope, req: Request) -> Result<()> {
    validate(&req)?;
    let now = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let mut writer = FixtureWriteSession::open(root, &now)?;
    let store = writer.workspace_publication_store()?;
    admit_queue(root, store, scope, &req)?;
    let before = store.public_source_snapshot(scope)?;
    let book = approved_book(&before, &req)?;
    let total = req.indexes.len();
    if !acknowledge("source_collection", 0, total)? {
        return terminal(scope, "CANCELLED", total, Value::Null);
    }
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    let (toc, captured, stopped, failure) = runtime.block_on(capture(book, &before, &req))?;
    if stopped || captured.is_empty() {
        return terminal(
            scope,
            if stopped {
                "CANCELLED"
            } else {
                "REVIEW_REQUIRED"
            },
            total,
            json!({"inserted":[],"attempted":captured.len(),"error":failure}),
        );
    }
    if !acknowledge("source_commit", captured.len(), total)? {
        return terminal(scope, "CANCELLED", total, json!({"inserted":[]}));
    }
    let result = store.append_public_source(scope, &before, &toc, &captured)?;
    if let Some(approval) = &req.queue {
        queue::record(store, scope, approval, &result, failure.is_empty())?;
    }
    drop(writer);
    terminal(
        scope,
        if failure.is_empty() {
            "FINISHED"
        } else {
            "REVIEW_REQUIRED"
        },
        total,
        json!({"inserted":result["inserted"],"toc_count":result["toc_count"],"error":failure}),
    )
}
