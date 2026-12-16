//! Existing automation run and event tables; legacy plans remain untouched.
use super::{model::QueueRequest, review::review_queue};
use crate::{
    open_read_only,
    project_store::base::{query, ProjectStore},
    Result,
};
use rusqlite::params;
use serde_json::{json, Value};
use std::path::Path;

pub struct QueueState {
    pub id: i64,
    pub request: QueueRequest,
}

fn decode(row: &Value, account: i64) -> Result<QueueState> {
    let id = row["id"]
        .as_i64()
        .filter(|id| *id > 0)
        .ok_or("missing run ID")?;
    let entries = row["plan"]
        .as_array()
        .ok_or("legacy run requires separate review")?;
    let mut books = Vec::new();
    for entry in entries {
        if entry["native_queue"] != 1 || entry["account"] != account {
            return Err("legacy or other-account auto-mode run is active".into());
        }
        books.push(serde_json::from_value(entry["selection"].clone())?);
    }
    let request = QueueRequest { account, books };
    request.validate()?;
    Ok(QueueState { id, request })
}

pub fn active_queue(store: &ProjectStore, account: i64) -> Result<Option<QueueState>> {
    let row = store.active_automation_run()?;
    if row.is_null() {
        return Ok(None);
    }
    Ok(Some(decode(&row, account)?))
}

pub fn catalog(store: &ProjectStore, account: i64) -> Result<Vec<Value>> {
    if account <= 0 {
        return Err("select a Rulate account".into());
    }
    let rows = query(
        &store.conn,
        "SELECT p.id AS project,p.title_ru AS title,s.id AS source,s.source_url,s.toc_count,
         COALESCE(a.last_auto_chapter_index,0) AS cursor
         FROM projects p JOIN project_sources s ON s.project_id=p.id
         LEFT JOIN automation_project_state a ON a.project_id=p.id
         WHERE p.account_id=?1 AND p.lifecycle_status='active'
         AND p.rulate_book_id>0 AND s.toc_count>=0
         ORDER BY p.id,s.id LIMIT 257",
        params![account],
    )?;
    if rows.len() > 256 {
        return Err("auto-mode catalog exceeds 256 source bindings".into());
    }
    Ok(rows)
}

pub fn read_status(db: &Path, account: i64) -> Result<Value> {
    let store = ProjectStore {
        conn: open_read_only(db)?,
    };
    let tx = store.conn.unchecked_transaction()?;
    let active = match active_queue(&store, account) {
        Ok(Some(state)) => json!({
            "id":state.id,
            "review":review_queue(&store,&state.request).unwrap_or(Value::Null),
            "status":store.automation_status(state.id)?
        }),
        Ok(None) => Value::Null,
        Err(_) => json!({"blocked":true,"reason":"legacy or other-account run active"}),
    };
    let rows = if active.is_null() {
        catalog(&store, account)?
    } else {
        Vec::new()
    };
    let recovery = if active["id"].as_i64().is_some() {
        super::recovery::inspect(db, &active["review"])
    } else {
        Value::Null
    };
    tx.commit()?;
    Ok(json!({"active":active,"catalog":rows,"recovery":recovery,"remote_requests":0}))
}

pub fn preview(db: &Path, request: &QueueRequest) -> Result<Value> {
    let store = ProjectStore {
        conn: open_read_only(db)?,
    };
    let tx = store.conn.unchecked_transaction()?;
    let result = review_queue(&store, request)?;
    tx.commit()?;
    Ok(result)
}

pub fn history(db: &Path, account: i64, run: Option<i64>) -> Result<Value> {
    let store = ProjectStore {
        conn: open_read_only(db)?,
    };
    let tx = store.conn.unchecked_transaction()?;
    let result = if let Some(id) = run {
        let row = store.automation_run(id)?;
        decode(&row, account)?;
        json!({"run":store.automation_status(id)?,"events":store.automation_events(id,None,1000)?})
    } else {
        let runs = store.automation_runs(100)?;
        let rows = runs
            .iter()
            .filter(|row| decode(row, account).is_ok())
            .map(|row| json!({"id":row["id"],"status":row["status"],"created_at":row["created_at"],
                "current_stage":row["current_stage"],"current_project_id":row["current_project_id"]}))
            .collect::<Vec<_>>();
        json!({"runs":rows})
    };
    tx.commit()?;
    Ok(result)
}

pub fn save(store: &mut ProjectStore, request: &QueueRequest, expected: &str) -> Result<i64> {
    let review = review_queue(store, request)?;
    if review["fingerprint"] != expected {
        return Err("auto-mode review changed; review again".into());
    }
    if active_queue(store, request.account)?.is_some() {
        return Err("an auto-mode run is already active".into());
    }
    let plan = request
        .books
        .iter()
        .map(|book| {
            json!({"native_queue":1,"account":request.account,"selection":book,
            "project_id":book.project,"project_source_id":book.source,
            "start_index":book.first,"end_index":book.last,"status":"pending","stage":"review"})
        })
        .collect::<Vec<_>>();
    let id = store.create_automation_run(&plan)?;
    store.update_automation_run(id, &json!({"status":"paused","current_stage":"review"}))?;
    store.append_automation_event(
        id,
        0,
        "review",
        0,
        "info",
        "Native queue saved; no remote actions",
    )?;
    Ok(id)
}

pub fn resume(
    store: &ProjectStore,
    account: i64,
    run: i64,
    expected: &str,
) -> Result<(QueueState, Value)> {
    let state = active_queue(store, account)?.ok_or("no active native queue")?;
    if state.id != run {
        return Err("auto-mode run changed".into());
    }
    let review = review_queue(store, &state.request)?;
    if review["fingerprint"] != expected {
        return Err("auto-mode review changed; review again".into());
    }
    Ok((state, review))
}
