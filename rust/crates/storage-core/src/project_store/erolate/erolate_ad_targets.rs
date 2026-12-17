//! Existing chapter identities, deterministic ordering and durable receipt fences.
use crate::{project_store::base::query, Result};
use rusqlite::{params, Connection};
use serde_json::Value;

pub const MAX_AD_TASKS: usize = 5000;
pub const MAX_AD_PROJECTS: usize = 1000;

pub(super) fn valid_mode(mode: &str) -> bool {
    matches!(
        mode,
        "first_free" | "last_free" | "first_all" | "last_all" | "all_chapters"
    )
}

pub(super) fn targets(conn: &Connection, project: i64, mode: &str) -> Result<Vec<Value>> {
    select(conn, project, mode, None)
}

/// First/last modes still select the actual first/last chapter before matching.
/// All-chapter mode uses a single identity lookup instead of rebuilding the book.
pub(super) fn selected(
    conn: &Connection,
    project: i64,
    mode: &str,
    chapter: i64,
) -> Result<Vec<Value>> {
    let filter = (mode == "all_chapters").then_some(chapter);
    let mut rows = select(conn, project, mode, filter)?;
    rows.retain(|row| row["rulate_chapter_id"] == chapter);
    Ok(rows)
}

fn select(
    conn: &Connection,
    project: i64,
    mode: &str,
    chapter: Option<i64>,
) -> Result<Vec<Value>> {
    if !valid_mode(mode) {
        return Err("invalid Erolate chapter selection mode".into());
    }
    let limit = if mode == "all_chapters" && chapter.is_none() {
        MAX_AD_TASKS + 1
    } else {
        1
    };
    let rows = query(
        conn,
        "SELECT r.rulate_chapter_id,r.toc_order,r.chapter_number,r.chapter_title,
                r.chapter_url,COALESCE(r.is_paid,0) AS is_paid,
                COALESCE(r.is_delayed,0) AS is_delayed,p.rulate_book_id
         FROM rulate_chapters r JOIN projects p ON p.id=r.project_id
         WHERE r.project_id=?1 AND r.rulate_chapter_id>0
         AND (?4 IS NULL OR r.rulate_chapter_id=?4)
         AND (?2='all_chapters' OR COALESCE(r.is_delayed,0)=0)
         AND (?2 NOT IN ('first_free','last_free') OR COALESCE(r.is_paid,0)=0)
         ORDER BY CASE WHEN ?2 IN ('last_free','last_all') THEN r.toc_order END DESC,
                  CASE WHEN ?2 IN ('last_free','last_all') THEN r.rulate_chapter_id END DESC,
                  r.toc_order,r.rulate_chapter_id
         LIMIT ?3",
        params![project, mode, limit as i64, chapter],
    )?;
    if rows.len() > MAX_AD_TASKS {
        return Err("Erolate preview exceeds 5000 existing chapter targets".into());
    }
    Ok(rows)
}

pub(super) fn chapter_url(row: &Value) -> Result<String> {
    let book = row["rulate_book_id"].as_i64().unwrap_or(0);
    let chapter = row["rulate_chapter_id"].as_i64().unwrap_or(0);
    if book <= 0 || chapter <= 0 {
        return Err("invalid existing Rulate chapter identity".into());
    }
    let canonical = format!("https://tl.rulate.ru/book/{book}/{chapter}");
    let stored = row["chapter_url"].as_str().unwrap_or("").trim();
    if stored.is_empty() || stored == canonical {
        Ok(canonical)
    } else {
        Err("chapter URL differs from its stored book/chapter IDs".into())
    }
}

pub(super) fn history(conn: &Connection, project: i64, chapter: i64) -> Result<Vec<Value>> {
    let rows = query(
        conn,
        "SELECT link_id,erolate_book_id,html_hash,status,action,advertised_book_ids,updated_at
         FROM erolate_ad_log WHERE project_id=?1 AND rulate_chapter_id=?2
         ORDER BY link_id LIMIT 101",
        params![project, chapter],
    )?;
    if rows.len() > 100 {
        return Err("oversized Erolate receipt history; manual review required".into());
    }
    Ok(rows)
}

pub(super) fn refusal(rows: &[Value], link: i64, book: i64, digest: &str) -> Option<&'static str> {
    if rows.iter().any(|row| row["status"] == "review") {
        return Some("RECONCILE_REQUIRED");
    }
    if rows.iter().any(|row| {
        row["link_id"] == link
            && row["erolate_book_id"] == book
            && row["status"] == "done"
            && row["html_hash"] == digest
    }) {
        return Some("ALREADY_CURRENT");
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn exact_existing_targets_and_receipt_fences() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE projects(id INTEGER PRIMARY KEY,rulate_book_id INTEGER);
             INSERT INTO projects VALUES(1,10);
             CREATE TABLE rulate_chapters(project_id INTEGER,rulate_chapter_id INTEGER,
                toc_order INTEGER,chapter_number INTEGER,chapter_title TEXT,
                chapter_url TEXT,is_paid INTEGER,is_delayed INTEGER);
             INSERT INTO rulate_chapters VALUES
                (1,20,1,1,'Free first','',0,0),
                (1,21,2,2,'Paid','',1,0),
                (1,22,3,3,'Free last','',0,0),
                (1,23,4,4,'Paid last','',1,0),
                (1,24,5,5,'Delayed','',0,1);",
        )
        .unwrap();
        for (mode, chapter) in [
            ("first_free", 20),
            ("last_free", 22),
            ("first_all", 20),
            ("last_all", 23),
        ] {
            let rows = targets(&db, 1, mode).unwrap();
            assert_eq!(rows.len(), 1);
            assert_eq!(rows[0]["rulate_chapter_id"], chapter);
            assert_eq!(
                chapter_url(&rows[0]).unwrap(),
                format!("https://tl.rulate.ru/book/10/{chapter}")
            );
        }
        assert_eq!(targets(&db, 1, "all_chapters").unwrap().len(), 5);
        assert!(selected(&db, 1, "first_free", 22).unwrap().is_empty());
        assert_eq!(selected(&db, 1, "last_all", 23).unwrap().len(), 1);
        assert_eq!(selected(&db, 1, "all_chapters", 24).unwrap().len(), 1);
        assert!(targets(&db, 1, "wrong").is_err());
        db.execute_batch(
            "WITH RECURSIVE n(i) AS (SELECT 25 UNION ALL SELECT i+1 FROM n WHERE i<89)
             INSERT INTO rulate_chapters SELECT 1,i,i,i,'More','',0,0 FROM n;",
        )
        .unwrap();
        let large = targets(&db, 1, "all_chapters").unwrap();
        assert_eq!(large.len(), 70);
        assert_eq!(large.last().unwrap()["rulate_chapter_id"], 89);
        assert_eq!(selected(&db, 1, "all_chapters", 89).unwrap(), large[69..]);
        let mut row = targets(&db, 1, "first_free").unwrap().remove(0);
        row["chapter_url"] = json!("https://tl.rulate.ru/book/99/20");
        assert!(chapter_url(&row).is_err());
        let done = json!({"link_id":1,"erolate_book_id":4,"status":"done","html_hash":"same"});
        assert_eq!(
            refusal(std::slice::from_ref(&done), 1, 4, "same"),
            Some("ALREADY_CURRENT")
        );
        assert_eq!(refusal(std::slice::from_ref(&done), 1, 4, "changed"), None);
        let review = json!({"link_id":2,"status":"review"});
        assert_eq!(
            refusal(&[done, review], 1, 4, "same"),
            Some("RECONCILE_REQUIRED")
        );
    }
}
