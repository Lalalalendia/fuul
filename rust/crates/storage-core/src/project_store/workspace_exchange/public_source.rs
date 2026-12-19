//! Source collection is append-only, with exact existing URL/index evidence.
#[path = "public_source/discovered.rs"]
mod discovered;
use super::{files, Scope};
use crate::{
    open_read_only,
    project_store::base::{changed, one, query, ProjectStore},
    Result,
};
use fuul_source_core::reader_page::clean_for_domain;
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::{collections::BTreeSet, path::Path};

fn snapshot(conn: &Connection, scope: Scope) -> Result<Value> {
    let source = one(
        conn,
        "SELECT ps.id,ps.source_url,ps.domain,ps.toc_count
         FROM project_sources ps JOIN projects p ON p.id=ps.project_id
         WHERE ps.id=?1 AND ps.project_id=?2 AND p.account_id=?3
         AND NOT EXISTS (SELECT 1 FROM project_source_catalog_links l WHERE l.project_source_id=ps.id)",
        params![scope.source,scope.project,scope.account],
    )?;
    if scope.account <= 0 || scope.project <= 0 || scope.source <= 0 || source.is_null() {
        return Err("unbound or externally managed public source".into());
    }
    let rows = query(
        conn,
        "SELECT chapter_index,chapter_url,
         CASE WHEN parse_status='fuul_toc' AND source_text='' AND text_len=0
         AND normalized_source_text='' AND edited_source_text='' AND edited_at=''
         AND translated_text='' AND translated_html='' AND translation_status=''
         AND publish_status='' AND rulate_chapter_id=0
         AND NOT EXISTS(SELECT 1 FROM source_rulate_links l
             WHERE l.project_source_id=source_chapters.project_source_id
             AND l.source_chapter_index=source_chapters.chapter_index)
         THEN 1 ELSE 0 END AS fillable
         FROM source_chapters WHERE project_source_id=? ORDER BY chapter_index",
        [scope.source],
    )?;
    if rows.len() > 5000 {
        return Err("source catalog exceeds supported size".into());
    }
    Ok(json!({"scope":scope,"source":source,"existing":rows}))
}

pub fn read_snapshot(root: &Path, scope: Scope) -> Result<Value> {
    let root = files::check_workspace(root)?;
    let conn = open_read_only(&root.join("projects.sqlite3"))?;
    let tx = conn.unchecked_transaction()?;
    let value = snapshot(&tx, scope)?;
    tx.commit()?;
    Ok(value)
}

fn validate_toc(before: &Value, toc: &[Value]) -> Result<BTreeSet<i64>> {
    let count = before["source"]["toc_count"]
        .as_i64()
        .ok_or("missing catalog count")?;
    if toc.is_empty() || toc.len() > 5000 || count < 0 || count as usize > toc.len() {
        return Err("incomplete or shrinking catalog".into());
    }
    let mut urls = BTreeSet::new();
    for (offset, row) in toc.iter().enumerate() {
        let url = row["url"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("missing URL")?;
        if row["index"].as_u64() != Some(offset as u64 + 1)
            || url.len() > 200
            || row["title"]
                .as_str()
                .is_none_or(|s| s.trim().is_empty() || s.len() > 1024)
            || !urls.insert(url)
        {
            return Err("invalid or duplicate catalog entry".into());
        }
    }
    let rows = before["existing"]
        .as_array()
        .ok_or("missing local catalog")?;
    let mut preserved = BTreeSet::new();
    for row in rows {
        let index = row["chapter_index"]
            .as_i64()
            .filter(|i| *i > 0)
            .ok_or("invalid cached index")?;
        let remote = toc
            .get(index as usize - 1)
            .ok_or("cached chapter missing")?;
        if remote["url"] != row["chapter_url"] || !preserved.insert(index) {
            return Err("cached chapter URL/index differs; no automatic renumbering".into());
        }
    }
    Ok(preserved)
}

pub fn reviewed_missing(before: &Value, toc: &[Value]) -> Result<Vec<i64>> {
    let preserved = validate_toc(before, toc)?;
    let fillable = fillable_indexes(before);
    Ok((1..=toc.len() as i64)
        .filter(|index| !preserved.contains(index) || fillable.contains(index))
        .collect())
}

fn fillable_indexes(before: &Value) -> BTreeSet<i64> {
    before["existing"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|row| row["fillable"].as_i64() == Some(1))
        .filter_map(|row| row["chapter_index"].as_i64())
        .collect()
}

fn insert(
    conn: &Connection,
    source: i64,
    domain: &str,
    toc: &[Value],
    captured: &[Value],
    protected: &BTreeSet<i64>,
) -> Result<Vec<i64>> {
    let mut inserted = Vec::new();
    let mut seen = BTreeSet::new();
    for row in captured {
        let index = row["index"]
            .as_i64()
            .filter(|i| *i > 0)
            .ok_or("invalid captured index")?;
        let entry = toc
            .get(index as usize - 1)
            .ok_or("capture outside approved catalog")?;
        let text = clean_for_domain(domain, row["text"].as_str().unwrap_or(""));
        if protected.contains(&index)
            || !seen.insert(index)
            || entry["url"] != row["url"]
            || text.trim().is_empty()
            || text.len() > 2 * 1024 * 1024
        {
            return Err("unconfirmed or already existing chapter".into());
        }
        changed(conn.execute(
            "INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,chapter_url,
             source_text,text_len,parse_status,parse_error) VALUES(?,?,?,?,?,?,'saved','')
             ON CONFLICT(project_source_id,chapter_index) DO UPDATE SET
               source_text=excluded.source_text,text_len=excluded.text_len,
               parse_status='saved',parse_error='',updated_at=CURRENT_TIMESTAMP
             WHERE source_chapters.parse_status='fuul_toc'
               AND source_chapters.chapter_url=excluded.chapter_url
               AND source_chapters.source_text='' AND source_chapters.text_len=0",
            params![source,index,entry["title"].as_str().ok_or("missing title")?,
                entry["url"].as_str().ok_or("missing chapter URL")?,text,text.chars().count() as i64],
        )?, "source append did not insert exactly one row")?;
        inserted.push(index);
    }
    Ok(inserted)
}

fn insert_toc_rows(
    conn: &Connection,
    source: i64,
    toc: &[Value],
    existing: &BTreeSet<i64>,
) -> Result<usize> {
    let mut added = 0;
    for row in toc {
        let index = row["index"].as_i64().ok_or("missing chapter index")?;
        if !existing.contains(&index) {
            changed(
                conn.execute(
                    "INSERT INTO source_chapters(project_source_id,chapter_index,
                     chapter_title,chapter_url,source_text,text_len,parse_status,parse_error)
                     VALUES(?1,?2,?3,?4,'',0,'fuul_toc','')",
                    params![
                        source,
                        index,
                        row["title"].as_str().ok_or("missing title")?,
                        row["url"].as_str().ok_or("missing URL")?
                    ],
                )?,
                "TOC insert lost",
            )?;
            added += 1;
        }
    }
    changed(
        conn.execute(
            "UPDATE project_sources SET toc_count=?1,updated_at=CURRENT_TIMESTAMP WHERE id=?2",
            params![toc.len() as i64, source],
        )?,
        "TOC count update lost",
    )?;
    Ok(added)
}

impl ProjectStore {
    /// Persist only new TOC rows. Existing chapter titles, links, IDs and bodies
    /// are not touched. Recheck the complete local catalog in the transaction.
    pub fn save_public_toc(
        &mut self,
        scope: Scope,
        before: &Value,
        toc: &[Value],
    ) -> Result<Value> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if snapshot(&tx, scope)? != *before {
            return Err("source changed after TOC review".into());
        }
        let existing = validate_toc(before, toc)?;
        let added = insert_toc_rows(&tx, scope.source, toc, &existing)?;
        tx.commit()?;
        Ok(json!({"added":added,"toc_count":toc.len()}))
    }

    pub fn public_source_snapshot(&self, scope: Scope) -> Result<Value> {
        snapshot(&self.conn, scope)
    }

    /// The caller holds the ordinary verified writer lease and has re-read the
    /// exact approved public catalog. Only absent rows or verified empty TOC stubs may be filled.
    pub fn append_public_source(
        &mut self,
        scope: Scope,
        before: &Value,
        toc: &[Value],
        captured: &[Value],
    ) -> Result<Value> {
        if captured.is_empty() || captured.len() > 32 {
            return Err("invalid confirmed collection batch".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if snapshot(&tx, scope)? != *before {
            return Err("source changed after collection review".into());
        }
        let preserved = validate_toc(before, toc)?;
        let fillable = fillable_indexes(before);
        let protected = preserved.difference(&fillable).copied().collect();
        let domain = before["source"]["domain"]
            .as_str()
            .ok_or("missing domain")?;
        let inserted = insert(&tx, scope.source, domain, toc, captured, &protected)?;
        changed(
            tx.execute(
                "UPDATE project_sources SET toc_count=?1,updated_at=CURRENT_TIMESTAMP WHERE id=?2",
                params![toc.len() as i64, scope.source],
            )?,
            "source catalog update lost",
        )?;
        tx.commit()?;
        Ok(json!({"inserted":inserted,"toc_count":toc.len()}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn append_is_atomic_and_preserves_every_existing_row() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE projects(id INTEGER PRIMARY KEY,account_id INTEGER);
             CREATE TABLE project_sources(id INTEGER PRIMARY KEY,project_id INTEGER,
                source_url TEXT,domain TEXT,toc_count INTEGER,updated_at TEXT);
             CREATE TABLE project_source_catalog_links(project_source_id INTEGER);
             CREATE TABLE source_chapters(project_source_id INTEGER,chapter_index INTEGER,
                chapter_url TEXT,chapter_title TEXT,source_text TEXT,text_len INTEGER,
                parse_status TEXT,parse_error TEXT,translated_text TEXT DEFAULT '',
                normalized_source_text TEXT DEFAULT '',edited_source_text TEXT DEFAULT '',
                edited_at TEXT DEFAULT '',translated_html TEXT DEFAULT '',
                translation_status TEXT DEFAULT '',publish_status TEXT DEFAULT '',
                rulate_chapter_id INTEGER DEFAULT 0,updated_at TEXT DEFAULT '',
                PRIMARY KEY(project_source_id,chapter_index));
             CREATE TABLE source_rulate_links(project_source_id INTEGER,source_chapter_index INTEGER);
             INSERT INTO projects VALUES(1,7);
             INSERT INTO project_sources VALUES(2,1,'https://101kks.com/book/123.html',
                '101kks.com',1,'old');
             INSERT INTO source_chapters(project_source_id,chapter_index,chapter_url,chapter_title,
                source_text,text_len,parse_status,parse_error,translated_text)
                VALUES(2,1,'https://101kks.com/txt/123/9.html','A','original',8,'saved','','translation');",
        )
        .unwrap();
        let mut store = ProjectStore { conn };
        let scope = Scope {
            account: 7,
            project: 1,
            source: 2,
        };
        let before = store.public_source_snapshot(scope).unwrap();
        let toc = vec![
            json!({"index":1,"url":"https://101kks.com/txt/123/9.html","title":"A"}),
            json!({"index":2,"url":"https://101kks.com/txt/123/10.html","title":"B"}),
            json!({"index":3,"url":"https://101kks.com/txt/123/11.html","title":"C"}),
        ];
        assert!(store.save_public_toc(scope, &before, &toc[..0]).is_err());
        let receipt = store.save_public_toc(scope, &before, &toc).unwrap();
        assert_eq!(receipt, json!({"added":2,"toc_count":3}));
        assert!(store.save_public_toc(scope, &before, &toc).is_err());
        let before = store.public_source_snapshot(scope).unwrap();
        assert_eq!(reviewed_missing(&before, &toc).unwrap(), vec![2, 3]);
        let original = query(&store.conn, "SELECT * FROM source_chapters", []).unwrap();
        let good = json!({"index":2,"url":toc[1]["url"],"text":"New original chapter."});
        let bad = json!({"index":1,"url":toc[0]["url"],"text":"Do not overwrite."});
        assert!(store
            .append_public_source(scope, &before, &toc, &[good.clone(), bad])
            .is_err());
        assert_eq!(store.public_source_snapshot(scope).unwrap(), before);
        assert_eq!(
            query(&store.conn, "SELECT * FROM source_chapters", []).unwrap(),
            original
        );
        let receipt = store
            .append_public_source(scope, &before, &toc, &[good])
            .unwrap();
        assert_eq!(receipt, json!({"inserted":[2],"toc_count":3}));
        assert_eq!(
            query(
                &store.conn,
                "SELECT * FROM source_chapters WHERE chapter_index=1",
                []
            )
            .unwrap(),
            original[..1].to_vec()
        );
        assert!(store
            .append_public_source(
                scope,
                &before,
                &toc,
                &[json!({"index":3,"url":toc[2]["url"],"text":"Another chapter."})]
            )
            .is_err());
        let foreign = Scope {
            account: 8,
            ..scope
        };
        assert!(store.public_source_snapshot(foreign).is_err());
    }

    #[test]
    fn exact_existing_indices_and_no_shrink() {
        let before = json!({"source":{"toc_count":2},"existing":[{"chapter_index":1,"chapter_url":"https://example.test/1"}]});
        let rows = vec![
            json!({"index":1,"url":"https://example.test/1","title":"A"}),
            json!({"index":2,"url":"https://example.test/2","title":"B"}),
        ];
        assert_eq!(reviewed_missing(&before, &rows).unwrap(), vec![2]);
        assert!(reviewed_missing(&before, &rows[..1]).is_err());
        let mut changed = rows.clone();
        changed[0]["url"] = json!("https://example.test/3");
        assert!(reviewed_missing(&before, &changed).is_err());
        changed[0]["url"] = changed[1]["url"].clone();
        assert!(reviewed_missing(&before, &changed).is_err());
    }
}
