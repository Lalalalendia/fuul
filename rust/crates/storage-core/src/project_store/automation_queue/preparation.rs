//! Read-only queue-bound provider preparation; never reserves or sends requests.
use super::{model::working_text, recovery::require_no_retained_batch, state::resume};
use crate::{
    open_read_only,
    project_store::{
        base::{query, ProjectStore},
        glossary_ops,
    },
    Result,
};
use fuul_source_core::chapter_context::sha;
use serde_json::{json, Value};
use std::path::Path;

fn pending(review: &Value) -> Result<&Value> {
    let book = review["books"]
        .as_array()
        .ok_or("missing queue books")?
        .iter()
        .find(|row| row["phase"] != "complete")
        .ok_or("no unfinished queue book")?;
    if book["phase"] != "translation" {
        return Err("finish the earlier queue stage before provider preparation".into());
    }
    Ok(book)
}

fn chapter_metadata(row: &Value, source: i64, index: i64) -> Result<Value> {
    let text = working_text(row);
    let length = text.chars().count();
    if row["project_source_id"] != source
        || row["chapter_index"] != index
        || row["parse_status"] != "saved"
        || text.trim().is_empty()
    {
        return Err("queue source chapter changed or has no working text".into());
    }
    Ok(json!({
        "chapter_index":index,"project_source_id":source,
        "chapter_title":row["chapter_title"],"parse_status":"saved",
        "working_text_len":length,"working_text_sha256":sha(text),"translated_text_len":row["translated_text_len"],
        "translation_status":row["translation_status"],"publish_status":row["publish_status"]
    }))
}

fn eligible(row: &Value) -> bool {
    row["translated_text_len"].as_i64() == Some(0)
        && row["translated_text"].as_str().is_some_and(str::is_empty)
        && row["translated_html"].as_str().is_some_and(str::is_empty)
        && row["publish_status"].as_str().is_some_and(str::is_empty)
        && row["translation_status"] != "translating"
}

fn project_chapters(store: &ProjectStore, book: &Value, source: i64) -> Result<Value> {
    let indexes: Vec<i64> = serde_json::from_value(book["missing_translation"].clone())?;
    if indexes.is_empty() || indexes.len() > 32 {
        return Err("invalid queue translation range".into());
    }
    let mut glossary = Vec::new();
    let mut translation = Vec::new();
    let mut blocked = Vec::new();
    for index in indexes {
        let row = store.get_chapter(source, index)?;
        let metadata = chapter_metadata(&row, source, index)?;
        glossary.push(metadata.clone());
        if blocked.is_empty() && eligible(&row) {
            translation.push(metadata);
        } else {
            blocked.push(index);
        }
    }
    Ok(json!({"glossary_chapters":glossary,"translation_chapters":translation,"blocked":blocked}))
}

/// The current saved queue and its exact fingerprint are rechecked in one read
/// transaction. The first unfinished book is the only permitted scope.
pub fn prepare_translation(db: &Path, account: i64, run: i64, expected: &str) -> Result<Value> {
    require_no_retained_batch(db)?;
    let store = ProjectStore {
        conn: open_read_only(db)?,
    };
    let tx = store.conn.unchecked_transaction()?;
    let (_, review) = resume(&store, account, run, expected)?;
    let book = pending(&review)?;
    let project = book["project"].as_i64().ok_or("missing project")?;
    let source = book["source"].as_i64().ok_or("missing source")?;
    let chapters = project_chapters(&store, book, source)?;
    let mirror = query(
        &tx,
        "SELECT original,rus,note,updated_at FROM project_glossary
         WHERE project_id=? ORDER BY original COLLATE NOCASE ASC,original ASC",
        [project],
    )?;
    let glossary = glossary_ops::card_snapshot(db, project, &mirror);
    tx.commit()?;
    Ok(json!({
        "status":"PREPARATION_REVIEW","run":run,"expected":expected,
        "account":account,"project":project,"source":source,
        "title":book["title"],"chapters":chapters,"glossary":glossary,
        "remote_requests":0
    }))
}

#[cfg(test)]
mod tests {
    use super::{chapter_metadata, eligible, pending};
    use serde_json::json;

    #[test]
    fn exact_first_book_and_body_free_projection() {
        let review = json!({"books":[{"phase":"complete"},{"phase":"translation","source":3},
            {"phase":"translation","source":4}]});
        assert_eq!(pending(&review).unwrap()["source"], 3);
        assert!(
            pending(&json!({"books":[{"phase":"source_parse"},{"phase":"translation"}]})).is_err()
        );
        let mut row = json!({"project_source_id":3,"chapter_index":5,"parse_status":"saved",
            "source_text":"secret body","normalized_source_text":"","edited_source_text":"",
            "edited_at":"","translated_text":"","translated_html":"","translated_text_len":0,"publish_status":"",
            "translation_status":"","chapter_title":"Chapter"});
        let metadata = chapter_metadata(&row, 3, 5).unwrap();
        assert_eq!(metadata["working_text_len"], 11);
        assert!(!metadata.to_string().contains("secret body"));
        let mut edited = row.clone();
        edited["edited_at"] = json!("reviewed");
        edited["edited_source_text"] = json!("           ");
        assert!(chapter_metadata(&edited, 3, 5).is_err());
        edited["edited_source_text"] = json!("other text!");
        let new_metadata = chapter_metadata(&edited, 3, 5).unwrap();
        assert_eq!(
            new_metadata["working_text_len"],
            metadata["working_text_len"]
        );
        assert_ne!(
            new_metadata["working_text_sha256"],
            metadata["working_text_sha256"]
        );
        assert!(chapter_metadata(&row, 4, 5).is_err());
        assert!(eligible(&row));
        row["translated_html"] = json!("<p>existing translation</p>");
        assert!(!eligible(&row));
        row["translated_html"] = json!("");
        row["translated_text"] = json!("existing translation");
        row["translation_status"] = json!("stale");
        assert!(!eligible(&row));
    }
}
