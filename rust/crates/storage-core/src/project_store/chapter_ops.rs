//! Source/translation persistence on the current legacy schema.
//! Prepared target HTML/text has already passed the caller's title cleanup.
use super::base::{changed, clean, query, require_id, ProjectStore};
use crate::Result;
use regex::Regex;
use rusqlite::{
    params, params_from_iter, types::Value as SqlValue, OptionalExtension, TransactionBehavior,
};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::OnceLock,
};

fn field<'a>(item: &'a Value, key: &str) -> &'a str {
    item[key].as_str().unwrap_or("")
}
fn index(item: &Value) -> Result<i64> {
    let n = item["chapter_index"]
        .as_i64()
        .ok_or("missing chapter index")?;
    require_id(n)?;
    Ok(n)
}
fn unique_indexes(indexes: &[i64]) -> Vec<i64> {
    indexes
        .iter()
        .copied()
        .filter(|n| *n > 0)
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}
fn placeholders(n: usize) -> String {
    vec!["?"; n].join(",")
}
fn source_text(domain: &str, text: &str) -> String {
    let domain = clean(domain).to_lowercase();
    let host = domain
        .split("://")
        .last()
        .unwrap_or("")
        .split('/')
        .next()
        .unwrap_or("")
        .split(':')
        .next()
        .unwrap_or("")
        .trim_matches(|c| matches!(c, '.' | '/' | ' '));
    let host = host.strip_prefix("www.").unwrap_or(host);
    if host != "101kks.com" && !host.ends_with(".101kks.com") {
        return text.to_owned();
    }
    static PATTERNS: OnceLock<(Regex, Regex, Regex, Regex)> = OnceLock::new();
    let (date, author, both, tag) = PATTERNS.get_or_init(|| {
        (
            Regex::new(r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?$").unwrap(),
            Regex::new(r"^作者\s*[：:]\s*\S.*$").unwrap(),
            Regex::new(
                r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?\s+作者\s*[：:]\s*\S.*$",
            )
            .unwrap(),
            Regex::new(r"^[\p{L}\p{N}_\u{3400}-\u{9fff}\u{F900}-\u{FAFF}·・-]{1,12}$").unwrap(),
        )
    });
    let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
    let lines = normalized.split('\n').collect::<Vec<_>>();
    let next = |start: usize| (start..lines.len()).find(|&i| !clean(lines[i]).is_empty());
    let Some(first) = next(0) else {
        return text.to_owned();
    };
    let mut cursor = if both.is_match(clean(lines[first])) {
        first + 1
    } else if date.is_match(clean(lines[first])) {
        let Some(a) = next(first + 1) else {
            return text.to_owned();
        };
        if !author.is_match(clean(lines[a])) {
            return text.to_owned();
        }
        a + 1
    } else {
        return text.to_owned();
    };
    for _ in 0..32 {
        let Some(i) = next(cursor) else {
            break;
        };
        let line = clean(lines[i]);
        if !tag.is_match(line)
            || line
                .chars()
                .any(|c| "。！？!?；;，,：:“”‘’（）()【】[]《》〈〉…～~".contains(c))
        {
            break;
        }
        cursor = i + 1;
    }
    clean(&lines[cursor..].join("\n")).to_owned()
}

#[derive(Clone, Debug)]
pub struct PreparedTranslation {
    pub chapter_index: i64,
    pub html: String,
    pub text: String,
    pub status: String,
    pub error: String,
    pub source_hash: String,
    pub quality_status: String,
    pub quality: Value,
    pub revision_id: i64,
}
impl PreparedTranslation {
    /// Typed transport constructor. No duplicate-heading HTML cleanup here.
    pub fn from_prepared_payload(item: &Value) -> Result<Self> {
        let status = field(item, "translation_status");
        Ok(Self {
            chapter_index: index(item)?,
            html: field(item, "translated_html").to_owned(),
            text: field(item, "translated_text").to_owned(),
            status: if status.is_empty() {
                "translated".into()
            } else {
                status.into()
            },
            error: field(item, "translation_error").into(),
            source_hash: field(item, "translation_source_hash").into(),
            quality_status: field(item, "translation_quality_status").into(),
            quality: if item["translation_quality"].is_object() {
                item["translation_quality"].clone()
            } else {
                json!({})
            },
            revision_id: item["translation_revision_id"].as_i64().unwrap_or(0),
        })
    }
}
impl ProjectStore {
    pub fn save_source_chapters(&mut self, source: i64, chapters: &[Value]) -> Result<usize> {
        require_id(source)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let domain:String=tx.query_row("SELECT CASE WHEN domain<>'' THEN domain ELSE source_url END FROM project_sources WHERE id=?",[source],|r|r.get(0)).optional()?.ok_or("Источник проекта не найден")?;
        for item in chapters {
            index(item)?;
        }
        if chapters.is_empty() {
            return Ok(0);
        }
        for item in chapters {
            let text = source_text(&domain, field(item, "source_text"));
            let status = field(item, "parse_status");
            tx.execute(
                r#"INSERT INTO source_chapters(
                    project_source_id, chapter_index, chapter_title, chapter_url, source_text,
                    text_len, parse_status, parse_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_source_id, chapter_index) DO UPDATE SET
                    chapter_title = excluded.chapter_title,
                    chapter_url = excluded.chapter_url,
                    source_text = excluded.source_text,
                    text_len = excluded.text_len,
                    normalized_source_text = CASE
                        WHEN source_chapters.source_text <> excluded.source_text THEN ''
                        ELSE source_chapters.normalized_source_text
                    END,
                    normalized_text_len = CASE
                        WHEN source_chapters.source_text <> excluded.source_text THEN 0
                        ELSE source_chapters.normalized_text_len
                    END,
                    normalization_status = CASE
                        WHEN source_chapters.source_text <> excluded.source_text THEN ''
                        ELSE source_chapters.normalization_status
                    END,
                    normalization_meta_json = CASE
                        WHEN source_chapters.source_text <> excluded.source_text THEN '{}'
                        ELSE source_chapters.normalization_meta_json
                    END,
                    normalized_at = CASE
                        WHEN source_chapters.source_text <> excluded.source_text THEN ''
                        ELSE source_chapters.normalized_at
                    END,
                    parse_status = excluded.parse_status,
                    parse_error = excluded.parse_error,
                    translation_status = CASE
                        WHEN source_chapters.source_text <> excluded.source_text
                         AND source_chapters.translated_text <> ''
                         AND TRIM(source_chapters.edited_at) = '' THEN 'stale'
                        ELSE source_chapters.translation_status
                    END,
                    updated_at = CURRENT_TIMESTAMP"#,
                params![
                    source,
                    index(item)?,
                    field(item, "chapter_title"),
                    field(item, "chapter_url"),
                    text,
                    text.chars().count() as i64,
                    if status.is_empty() { "saved" } else { status },
                    field(item, "parse_error")
                ],
            )?;
        }
        let (toc, pending): (i64, i64) = tx.query_row(
            "SELECT toc_count,last_new_chapters FROM project_sources WHERE id=?",
            [source],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )?;
        if toc > 0 && pending > 0 {
            let first = (toc - pending + 1).max(1);
            let collected:i64=tx.query_row("SELECT COUNT(*) FROM source_chapters WHERE project_source_id=? AND chapter_index BETWEEN ? AND ? AND TRIM(source_text)<>''",params![source,first,toc],|r|r.get(0))?;
            if collected >= pending {
                tx.execute(
                    "UPDATE project_sources SET last_new_chapters=0 WHERE id=?",
                    [source],
                )?;
            }
        }
        tx.commit()?;
        Ok(chapters.len())
    }
    /// Append confirmed source text without altering any existing row, including
    /// failed placeholders, edits, translations, or publication metadata.
    /// The caller must own the offline profile and establish chapter identity.
    /// Validate the selected source and reject external-catalog bindings in the
    /// same transaction as the inserts. Existing replacement APIs are unchanged.
    pub fn append_missing_source_chapters(
        &mut self,
        source: i64,
        expected_url: &str,
        expected_domain: &str,
        chapters: &[Value],
    ) -> Result<Vec<i64>> {
        require_id(source)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let (url, domain, toc): (String, String, i64) = tx
            .query_row(
                "SELECT source_url,domain,toc_count FROM project_sources ps WHERE id=? AND NOT EXISTS (SELECT 1 FROM project_source_catalog_links WHERE project_source_id=ps.id)",
                [source],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .optional()?
            .ok_or("source binding missing or externally managed")?;
        if url != expected_url || domain != expected_domain || toc <= 0 {
            return Err("source binding changed".into());
        }
        let mut seen = BTreeSet::new();
        let mut inserted = Vec::new();
        for item in chapters {
            let idx = index(item)?;
            let chapter_url = field(item, "chapter_url");
            let text = source_text(&domain, field(item, "source_text"));
            if idx > toc
                || !seen.insert(idx)
                || clean(chapter_url).is_empty()
                || clean(&text).is_empty()
            {
                return Err("invalid confirmed source chapter".into());
            }
            let rows = tx.execute(
                "INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,chapter_url,source_text,text_len,parse_status,parse_error) VALUES(?,?,?,?,?,?,'saved','') ON CONFLICT(project_source_id,chapter_index) DO NOTHING",
                params![
                    source,
                    idx,
                    field(item, "chapter_title"),
                    chapter_url,
                    text,
                    text.chars().count() as i64
                ],
            )?;
            if rows == 1 {
                inserted.push(idx);
            }
        }
        tx.commit()?;
        Ok(inserted)
    }

    pub fn chapters_range(
        &self,
        source: i64,
        start: i64,
        end: Option<i64>,
        saved: bool,
    ) -> Result<Vec<Value>> {
        let start = start.max(1);
        let mut sql = String::from(
            "SELECT * FROM source_chapters WHERE project_source_id=? AND chapter_index>=?",
        );
        let mut args = vec![source, start];
        if let Some(end) = end {
            sql.push_str(" AND chapter_index<=?");
            args.push(end.max(start));
        }
        if saved {
            sql.push_str(" AND parse_status='saved'");
        }
        sql.push_str(" ORDER BY chapter_index ASC");
        query(&self.conn, &sql, params_from_iter(args))
    }
    pub fn chapters_by_indexes(
        &self,
        source: i64,
        indexes: &[i64],
        saved: bool,
    ) -> Result<Vec<Value>> {
        let ids = unique_indexes(indexes);
        if source <= 0 || ids.is_empty() {
            return Ok(vec![]);
        }
        let sql=format!("SELECT * FROM source_chapters WHERE project_source_id=? AND chapter_index IN ({}){} ORDER BY chapter_index ASC",placeholders(ids.len()),if saved{" AND parse_status='saved'"}else{""});
        query(
            &self.conn,
            &sql,
            params_from_iter(std::iter::once(source).chain(ids)),
        )
    }
    pub fn save_prepared_translations(
        &mut self,
        source: i64,
        items: &[PreparedTranslation],
    ) -> Result<usize> {
        require_id(source)?;
        let mut by_index = BTreeMap::new();
        for item in items {
            require_id(item.chapter_index)?;
            by_index.insert(item.chapter_index, item);
        }
        if by_index.is_empty() {
            return Ok(0);
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let mut protected = BTreeSet::new();
        for &idx in by_index.keys() {
            let edited:String=tx.query_row("SELECT translation_edited_at FROM source_chapters WHERE project_source_id=? AND chapter_index=?",params![source,idx],|r|r.get::<_,Option<String>>(0)).optional()?.ok_or("Одна или несколько source-глав для перевода не найдены")?.unwrap_or_default();
            if !clean(&edited).is_empty() {
                protected.insert(idx);
            }
        }
        let mut count = 0;
        for (&idx, item) in &by_index {
            if protected.contains(&idx) {
                continue;
            }
            let quality = if item.quality.is_object() {
                item.quality.clone()
            } else {
                json!({})
            };
            tx.execute(r#"UPDATE source_chapters
                SET translated_html = ?, translated_text = ?, translated_text_len = ?,
                    translation_status = ?, translation_error = ?, translation_source_hash = ?,
                    translation_quality_status = ?, translation_quality_json = ?, translation_revision_id = ?,
                    translation_qc_json = '{}', translated_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ? AND translation_edited_at = ''"#,params![item.html,item.text,item.text.chars().count() as i64,item.status,item.error,item.source_hash,item.quality_status,serde_json::to_string(&quality)?,item.revision_id,source,idx])?;
            count += 1;
        }
        tx.commit()?;
        Ok(count)
    }
    pub fn save_prepared_edit(
        &mut self,
        source: i64,
        idx: i64,
        html: &str,
        text: &str,
    ) -> Result<()> {
        require_id(source)?;
        require_id(idx)?;
        if clean(text).is_empty() {
            return Err("Отредактированный перевод пуст".into());
        }
        changed(self.conn.execute(r#"UPDATE source_chapters
                SET translated_html = ?, translated_text = ?, translated_text_len = ?,
                    translation_status = 'edited', translation_error = '', translation_qc_json = '{}',
                    translation_quality_status = '', translation_quality_json = '{}', translation_revision_id = 0,
                    translated_at = CASE WHEN translated_at <> '' THEN translated_at ELSE CURRENT_TIMESTAMP END,
                    translation_edited_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ?"#,params![html,text,text.chars().count() as i64,source,idx])?,"Глава источника не найдена")
    }
    pub fn save_translation_cleanup(
        &mut self,
        source: i64,
        idx: i64,
        html: &str,
        text: &str,
    ) -> Result<()> {
        require_id(source)?;
        require_id(idx)?;
        if clean(text).is_empty() {
            return Err("Очищенный перевод пуст".into());
        }
        changed(
            self.conn.execute(
                r#"UPDATE source_chapters
                SET translated_html = ?, translated_text = ?, translated_text_len = ?,
                    translation_qc_json = '{}', updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ? AND translated_text <> ''"#,
                params![html, text, text.chars().count() as i64, source, idx],
            )?,
            "Переведённая глава не найдена",
        )
    }
    pub fn clear_translation(&mut self, source: i64, idx: i64) -> Result<()> {
        require_id(source)?;
        require_id(idx)?;
        changed(
            self.conn.execute(
                r#"UPDATE source_chapters
                SET translated_html = '', translated_text = '', translated_text_len = 0,
                    translation_status = '', translation_error = '', translation_source_hash = '',
                    translated_at = '', translation_edited_at = '',
                    translation_qc_json = '{}', translation_quality_status = '',
                    translation_quality_json = '{}', translation_revision_id = 0,
                    updated_at = CURRENT_TIMESTAMP
                WHERE project_source_id = ? AND chapter_index = ? AND translated_text_len > 0"#,
                params![source, idx],
            )?,
            "Переведённая глава не найдена",
        )
    }
    pub fn translated_texts(&self, source: i64) -> Result<Vec<Value>> {
        if source <= 0 {
            return Ok(vec![]);
        }
        query(&self.conn,"SELECT chapter_index,chapter_title,translated_text,substr(translated_html,1,2048) AS translated_html_head FROM source_chapters WHERE project_source_id=? AND translated_text_len>0 ORDER BY chapter_index ASC",[source])
    }
    pub fn mark_translation_failed(
        &mut self,
        source: i64,
        indexes: &[i64],
        error: &str,
    ) -> Result<usize> {
        let ids = unique_indexes(indexes);
        if ids.is_empty() {
            return Ok(0);
        }
        let sql=format!("UPDATE source_chapters SET translation_status='failed',translation_error=?,updated_at=CURRENT_TIMESTAMP WHERE project_source_id=? AND chapter_index IN ({}) AND translation_edited_at='' AND translated_text=''",placeholders(ids.len()));
        let mut args = vec![SqlValue::Text(error.into()), SqlValue::Integer(source)];
        args.extend(ids.into_iter().map(SqlValue::Integer));
        Ok(self.conn.execute(&sql, params_from_iter(args))?)
    }
    pub fn retryable_failed_indexes(&self, source: i64, indexes: &[i64]) -> Result<Vec<i64>> {
        if source <= 0 {
            return Ok(vec![]);
        }
        let ids = unique_indexes(indexes);
        let mut sql=String::from("SELECT chapter_index FROM source_chapters WHERE project_source_id=? AND parse_status='saved' AND translation_status='failed' AND translation_edited_at='' AND translated_text_len=0");
        if !ids.is_empty() {
            sql.push_str(&format!(
                " AND chapter_index IN ({})",
                placeholders(ids.len())
            ));
        }
        sql.push_str(" ORDER BY chapter_index ASC");
        let mut stmt = self.conn.prepare(&sql)?;
        let rows = stmt.query_map(params_from_iter(std::iter::once(source).chain(ids)), |r| {
            r.get::<_, i64>(0)
        })?;
        Ok(rows.collect::<rusqlite::Result<Vec<_>>>()?)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cleanup_is_signature_anchored() {
        let text = "短句\r\n这是正常正文。";
        assert_eq!(source_text("101kks.com", text), text);
        let noise = "2025-01-02 12:34\n作者：名字\n玄幻\n这是正常正文。";
        assert_eq!(source_text("www.101kks.com", noise), "这是正常正文。");
        assert_eq!(source_text("example.test", noise), noise);
    }
}
