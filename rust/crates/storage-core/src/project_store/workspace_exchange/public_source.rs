//! Source collection is append-only, with exact existing URL/index evidence.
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
        "SELECT chapter_index,chapter_url FROM source_chapters
         WHERE project_source_id=? ORDER BY chapter_index",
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
    let count = before["source"]["toc_count"].as_i64().ok_or("missing catalog count")?;
    if toc.is_empty() || toc.len() > 5000 || count < 0 || count as usize > toc.len() {
        return Err("incomplete or shrinking catalog".into());
    }
    let mut urls = BTreeSet::new();
    for (offset, row) in toc.iter().enumerate() {
        let url = row["url"].as_str().filter(|s| !s.is_empty()).ok_or("missing URL")?;
        if row["index"].as_u64() != Some(offset as u64 + 1)
            || url.len() > 200
            || row["title"].as_str().is_none_or(|s| s.trim().is_empty() || s.len() > 1024)
            || !urls.insert(url)
        {
            return Err("invalid or duplicate catalog entry".into());
        }
    }
    let rows = before["existing"].as_array().ok_or("missing local catalog")?;
    let mut preserved = BTreeSet::new();
    for row in rows {
        let index = row["chapter_index"].as_i64().filter(|i| *i > 0).ok_or("invalid cached index")?;
        let remote = toc.get(index as usize - 1).ok_or("cached chapter missing")?;
        if remote["url"] != row["chapter_url"] || !preserved.insert(index) {
            return Err("cached chapter URL/index differs; no automatic renumbering".into());
        }
    }
    Ok(preserved)
}

pub fn reviewed_missing(before: &Value, toc: &[Value]) -> Result<Vec<i64>> {
    let preserved = validate_toc(before, toc)?;
    Ok((1..=toc.len() as i64)
        .filter(|index| !preserved.contains(index))
        .collect())
}

fn insert(
    conn: &Connection,
    source: i64,
    domain: &str,
    toc: &[Value],
    captured: &[Value],
    preserved: &BTreeSet<i64>,
) -> Result<Vec<i64>> {
    let mut inserted = Vec::new();
    let mut seen = BTreeSet::new();
    for row in captured {
        let index = row["index"].as_i64().filter(|i| *i > 0).ok_or("invalid captured index")?;
        let entry = toc.get(index as usize - 1).ok_or("capture outside approved catalog")?;
        let text = clean_for_domain(domain, row["text"].as_str().unwrap_or(""));
        if preserved.contains(&index)
            || !seen.insert(index)
            || entry["url"] != row["url"]
            || text.trim().is_empty()
            || text.len() > 2 * 1024 * 1024
        {
            return Err("unconfirmed or already existing chapter".into());
        }
        changed(conn.execute(
            "INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,chapter_url,
             source_text,text_len,parse_status,parse_error) VALUES(?,?,?,?,?,?,'saved','')",
            params![source,index,entry["title"].as_str().ok_or("missing title")?,
                entry["url"].as_str().ok_or("missing chapter URL")?,text,text.chars().count() as i64],
        )?, "source append did not insert exactly one row")?;
        inserted.push(index);
    }
    Ok(inserted)
}

impl ProjectStore {
    pub fn public_source_snapshot(&self, scope: Scope) -> Result<Value> {
        snapshot(&self.conn, scope)
    }

    /// The caller holds the ordinary verified writer lease and has re-read the
    /// exact approved public catalog. Never write into a preexisting chapter.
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
        let tx = self.conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if snapshot(&tx, scope)? != *before {
            return Err("source changed after collection review".into());
        }
        let preserved = validate_toc(before, toc)?;
        let domain = before["source"]["domain"].as_str().ok_or("missing domain")?;
        let inserted = insert(&tx, scope.source, domain, toc, captured, &preserved)?;
        changed(tx.execute(
            "UPDATE project_sources SET toc_count=?1,updated_at=CURRENT_TIMESTAMP WHERE id=?2",
            params![toc.len() as i64, scope.source],
        )?, "source catalog update lost")?;
        tx.commit()?;
        Ok(json!({"inserted":inserted,"toc_count":toc.len()}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_existing_indices_and_no_shrink() {
        let before = json!({"source":{"toc_count":2},"existing":[{"chapter_index":1,"chapter_url":"https://example.test/1"}]});
        let rows = vec![json!({"index":1,"url":"https://example.test/1","title":"A"}),
            json!({"index":2,"url":"https://example.test/2","title":"B"})];
        assert_eq!(reviewed_missing(&before, &rows).unwrap(), vec![2]);
        assert!(reviewed_missing(&before, &rows[..1]).is_err());
        let mut changed = rows.clone();
        changed[0]["url"] = json!("https://example.test/3");
        assert!(reviewed_missing(&before, &changed).is_err());
        changed[0]["url"] = changed[1]["url"].clone();
        assert!(reviewed_missing(&before, &changed).is_err());
    }
}
