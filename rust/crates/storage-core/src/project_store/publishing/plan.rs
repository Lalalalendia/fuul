//! Prepare an immutable source revision and exact account/book scope before any remote write.
use crate::{
    project_store::base::{clean, one, query, ProjectStore},
    Result,
};
use fuul_source_core::{chapter_context::sha, publish_text};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

pub const CREATE_UNCERTAIN: &str = "RULATE_CREATE_UNCERTAIN";
pub const PENDING: &str = "RULATE_PENDING_V1";

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PublicationTarget {
    pub project: i64,
    pub source: i64,
    pub account: i64,
    pub site_user: i64,
    pub book: i64,
    pub book_url: String,
}

#[derive(Clone, Copy, Debug, serde::Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub struct ChapterSelection {
    pub index: i64,
    pub paid: bool,
    pub delayed: bool,
}

#[derive(Clone, Debug)]
pub struct PublicationItem {
    pub index: i64,
    pub title: String,
    pub html: String,
    pub remote_id: i64,
    pub paid: bool,
    pub delayed: bool,
    revision: String,
}

pub struct PublicationPlan {
    pub target: PublicationTarget,
    pub items: Vec<PublicationItem>,
    pub skipped: Vec<Value>,
    pub gaps: Vec<Value>,
}

fn number(row: &Value, key: &str) -> i64 {
    row[key].as_i64().unwrap_or(0)
}

fn field<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

pub(super) fn target(conn: &Connection, project: i64, source: i64) -> Result<PublicationTarget> {
    let row = one(
        conn,
        "SELECT p.id,p.rulate_book_id,p.rulate_url,p.account_id,a.site_user_id
         FROM projects p JOIN project_sources s ON s.project_id=p.id
         JOIN rulate_accounts a ON a.id=p.account_id WHERE p.id=? AND s.id=?",
        params![project, source],
    )?;
    let result = PublicationTarget {
        project,
        source,
        book: number(&row, "rulate_book_id"),
        account: number(&row, "account_id"),
        site_user: number(&row, "site_user_id"),
        book_url: field(&row, "rulate_url").to_owned(),
    };
    if [
        project,
        source,
        result.book,
        result.account,
        result.site_user,
    ]
    .iter()
    .any(|id| *id <= 0)
    {
        return Err("invalid publication account/project/source binding".into());
    }
    Ok(result)
}

fn revision(row: &Value) -> String {
    sha(&json!([
        row["chapter_index"],
        row["chapter_title"],
        row["source_text"],
        row["normalized_source_text"],
        row["edited_source_text"],
        row["translation_status"],
        row["translated_text"],
        row["translated_html"],
        row["translation_source_hash"],
        row["translation_revision_id"]
    ])
    .to_string())
}

pub(super) fn ready(row: &Value) -> bool {
    matches!(field(row, "translation_status"), "translated" | "edited")
        && !clean(field(row, "translated_text")).is_empty()
}

fn ambiguous(row: &Value) -> bool {
    number(row, "rulate_chapter_id") <= 0
        && (field(row, "publish_error").starts_with(CREATE_UNCERTAIN)
            || (row["publish_status"] == "publishing" && row["publish_error"] != PENDING))
}

fn make(row: &Value, selection: ChapterSelection) -> Result<PublicationItem> {
    if ambiguous(row) {
        return Err(format!(
            "chapter {} needs remote create reconciliation",
            selection.index
        )
        .into());
    }
    prepare_item(row, selection)
}

pub(super) fn prepare_item(row: &Value, selection: ChapterSelection) -> Result<PublicationItem> {
    let prepared = publish_text::prepare(row)?;
    let html = field(&prepared, "html");
    if clean(html).is_empty() {
        return Err("empty publication body".into());
    }
    Ok(PublicationItem {
        index: selection.index,
        title: field(&prepared, "title").to_owned(),
        html: html.to_owned(),
        remote_id: number(row, "rulate_chapter_id").max(0),
        paid: selection.paid,
        delayed: selection.delayed,
        revision: revision(row),
    })
}

pub(super) fn current(
    conn: &Connection,
    scope: &PublicationTarget,
    item: &PublicationItem,
) -> Result<Value> {
    if target(conn, scope.project, scope.source)? != *scope {
        return Err("publication target binding changed".into());
    }
    let row = one(
        conn,
        "SELECT * FROM source_chapters WHERE project_source_id=? AND chapter_index=?",
        params![scope.source, item.index],
    )?;
    if !ready(&row) || revision(&row) != item.revision || row["publish_status"] == "published" {
        return Err("publication source revision changed or already published".into());
    }
    let expected = publish_text::prepare(&row)?;
    if expected["title"] != item.title || expected["html"] != item.html {
        return Err("publication body or title differs from source revision".into());
    }
    let remote = number(&row, "rulate_chapter_id").max(0);
    if item.remote_id > 0 && remote != item.remote_id {
        return Err("publication remote identity changed".into());
    }
    Ok(row)
}

fn reason(row: &Value) -> String {
    match field(row, "translation_status") {
        "failed" => {
            let error = clean(field(row, "translation_error"));
            if error.is_empty() {
                "ошибка перевода".into()
            } else {
                format!("ошибка перевода: {error}")
            }
        }
        "stale" => "перевод устарел".into(),
        _ if row["parse_status"] != "saved" => "source не собран".into(),
        "translated" | "edited" if number(row, "translated_text_len") > 0 => {
            "не выбрана для текущей выкладки".into()
        }
        _ => "перевод не готов".into(),
    }
}

fn gaps(conn: &Connection, source: i64, selected: &BTreeSet<i64>) -> Result<Vec<Value>> {
    let rows = query(conn,
        "SELECT chapter_index,chapter_title,parse_status,translation_status,translation_error,
         translated_text_len,publish_status FROM source_chapters WHERE project_source_id=? AND chapter_index>0 ORDER BY chapter_index",
        [source])?;
    let Some(first) = selected.first() else {
        return Ok(Vec::new());
    };
    let last = selected.last().expect("nonempty selection");
    let frontier = rows
        .iter()
        .filter(|r| number(r, "chapter_index") < *first && r["publish_status"] == "published")
        .map(|r| number(r, "chapter_index"))
        .max()
        .unwrap_or(0);
    Ok(rows.iter().filter(|r| {
        let n = number(r,"chapter_index");
        n > frontier && n <= *last && !selected.contains(&n) && r["publish_status"] != "published"
    }).map(|r| json!({"chapter_index":r["chapter_index"],"chapter_title":r["chapter_title"],"reason":reason(r)})).collect())
}

impl ProjectStore {
    pub fn plan_publication(
        &self,
        project: i64,
        source: i64,
        selection: &[ChapterSelection],
    ) -> Result<PublicationPlan> {
        let target = target(&self.conn, project, source)?;
        let mut requested = BTreeMap::new();
        for row in selection {
            if row.index <= 0 || requested.insert(row.index, *row).is_some() {
                return Err("invalid or duplicate publication selection".into());
            }
        }
        let mut items = Vec::new();
        let mut skipped = Vec::new();
        for (index, options) in requested {
            let row = self.get_chapter(source, index)?;
            if row.is_null() || row["publish_status"] == "published" || !ready(&row) {
                let why = if row.is_null() {
                    "missing"
                } else if row["publish_status"] == "published" {
                    "published"
                } else {
                    "unready"
                };
                skipped.push(json!({"chapter_index":index,"reason":why}));
            } else {
                items.push(make(&row, options)?);
            }
        }
        let selected = items.iter().map(|r| r.index).collect();
        let gaps = gaps(&self.conn, source, &selected)?;
        Ok(PublicationPlan {
            target,
            items,
            skipped,
            gaps,
        })
    }
}

/// The review includes the exact captured source/target revision, not only
/// the chapter number or the visible title. Never return chapter bodies.
impl PublicationPlan {
    pub fn review_items(&self) -> Vec<Value> {
        self.items
            .iter()
            .map(|item| {
                json!({
                    "index":item.index,"title":item.title,"remote_id":item.remote_id,
                    "paid":item.paid,"delayed":item.delayed,"revision":item.revision,
                    "html_sha256":sha(&item.html),"body_chars":item.html.chars().count()
                })
            })
            .collect()
    }
}
