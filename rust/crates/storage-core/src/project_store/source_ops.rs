//! Source binding, monitor and prepared source exchange.
use super::base::{changed, clean, one, query, require_id, ProjectStore};
use crate::Result;
use regex::Regex;
use rusqlite::{params, OptionalExtension, TransactionBehavior};
use serde_json::{json, Value};
use std::{collections::BTreeSet, sync::OnceLock};

fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn collapse_slashes(s: &str) -> String {
    let mut out = String::new();
    for c in s.chars() {
        if c != '/' || !out.ends_with('/') {
            out.push(c);
        }
    }
    out
}
/// Match legacy urlsplit semantics for ordinary HTTP(S) and absolute file URLs.
/// No WHATWG path/dot-segment or percent-encoding rewrite.
pub fn normalize_source_url(raw: &str) -> Result<String> {
    let s = clean(raw).replace(['\t', '\r', '\n'], "");
    let s = s.trim_start_matches(|c: char| c as u32 <= 32);
    let Some((scheme, rest)) = s.split_once(':') else {
        return Ok(String::new());
    };
    let mut scheme = scheme.to_ascii_lowercase();
    let rest = rest.split('#').next().unwrap_or("");
    let (authority, tail) = if let Some(rest) = rest.strip_prefix("//") {
        let end = rest.find(['/', '?']).unwrap_or(rest.len());
        rest.split_at(end)
    } else {
        ("", rest)
    };
    let (path, query) = tail.split_once('?').unwrap_or((tail, ""));
    let mut path = collapse_slashes(path);
    if scheme == "file" {
        if path.is_empty() {
            return Ok(String::new());
        }
        if !path.starts_with('/') {
            path.insert(0, '/');
        }
        return Ok(format!("file://{authority}{path}"));
    }
    if !matches!(scheme.as_str(), "http" | "https") || authority.is_empty() {
        return Ok(String::new());
    }
    let authority = authority.rsplit('@').next().unwrap_or("");
    // Unsupported unusual authorities fail explicitly rather than merging
    // unrelated sources; ordinary host/port URLs are the supported scope.
    if authority.contains(['[', ']', '\\']) {
        return Err("unsupported URL authority".into());
    }
    let (host, port) = authority.split_once(':').unwrap_or((authority, ""));
    let host = host.to_lowercase();
    if host.is_empty() {
        return Ok(String::new());
    }
    let port = if port.is_empty() {
        None
    } else {
        Some(port.parse::<u16>()?)
    };
    let mut netloc = host.clone();
    if let Some(p) = port {
        if p != 0 && !((scheme == "http" && p == 80) || (scheme == "https" && p == 443)) {
            netloc = format!("{host}:{p}");
        }
    }
    if path.is_empty() {
        path = "/".into();
    }
    if host.strip_prefix("www.").unwrap_or(&host) == "ixdzs8.com" {
        static RE: OnceLock<Regex> = OnceLock::new();
        if let Some(c) = RE
            .get_or_init(|| Regex::new(r"(?i)/read/(\d+)(?:/|$)").unwrap())
            .captures(&path)
        {
            path = format!("/read/{}/", &c[1]);
            netloc = "ixdzs8.com".into();
            scheme = "https".into();
        }
    }
    Ok(format!(
        "{scheme}://{netloc}{path}{}",
        if query.is_empty() {
            String::new()
        } else {
            format!("?{query}")
        }
    ))
}
pub fn source_url_identity(raw: &str) -> Result<String> {
    let url = normalize_source_url(raw)?;
    if url.is_empty() || url.starts_with("file:") {
        return Ok(url);
    }
    let rest = url.split_once("://").unwrap().1;
    let end = rest.find('/').unwrap_or(rest.len());
    let host = rest[..end].split(':').next().unwrap_or("");
    let host = host.strip_prefix("www.").unwrap_or(host);
    let (path, q) = rest[end..].split_once('?').unwrap_or((&rest[end..], ""));
    let path = if path == "/" {
        path
    } else {
        path.trim_end_matches('/')
    };
    Ok(format!(
        "{host}{path}{}",
        if q.is_empty() {
            String::new()
        } else {
            format!("?{q}")
        }
    ))
}
#[derive(Clone, Debug)]
pub struct SourceBinding<'a> {
    pub project: i64,
    pub book: i64,
    pub url: &'a str,
    pub domain: &'a str,
    pub external_id: &'a str,
    pub toc_count: i64,
    pub chrome: &'a str,
    pub profile: &'a str,
}
impl ProjectStore {
    pub fn bind_source(&mut self, v: SourceBinding<'_>) -> Result<i64> {
        let url = normalize_source_url(v.url)?;
        let identity = source_url_identity(&url)?;
        let domain = clean(v.domain).to_lowercase();
        let external = clean(v.external_id);
        if v.project <= 0
            || v.book <= 0
            || identity.is_empty()
            || domain.is_empty()
            || external.is_empty()
        {
            return Err("Некорректная привязка source к проекту".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let candidates=query(&tx,"SELECT id,source_url FROM project_sources WHERE project_id=? ORDER BY toc_count DESC,is_primary DESC,id ASC",[v.project])?;
        let mut existing = candidates
            .iter()
            .find(|r| clean(field(r, "source_url")) == url);
        if existing.is_none() {
            for row in &candidates {
                if source_url_identity(field(row, "source_url"))? == identity {
                    existing = Some(row);
                    break;
                }
            }
        }
        let existing = existing.and_then(|r| r["id"].as_i64());
        if let Some(id) = existing {
            if tx
                .query_row(
                    "SELECT 1 FROM project_source_catalog_links WHERE project_source_id=?",
                    [id],
                    |r| r.get::<_, i64>(0),
                )
                .optional()?
                .is_some()
            {
                return Err(
                    "Источник связан с внешним China Manager; нельзя перезаписывать его привязку"
                        .into(),
                );
            }
        }
        tx.execute(
            "UPDATE project_sources SET is_primary=0 WHERE project_id=?",
            [v.project],
        )?;
        let id = if let Some(id) = existing {
            tx.execute("UPDATE project_sources SET source_book_id=?,source_url=?,domain=?,external_book_id=?,toc_count=?,chrome_exe=?,profile_dir=?,is_primary=1,updated_at=CURRENT_TIMESTAMP WHERE id=?",params![v.book,url,domain,external,v.toc_count.max(0),clean(v.chrome),clean(v.profile),id])?;
            id
        } else {
            tx.execute("INSERT INTO project_sources(project_id,source_book_id,source_url,domain,external_book_id,toc_count,chrome_exe,profile_dir,is_primary) VALUES(?,?,?,?,?,?,?,?,1)",params![v.project,v.book,url,domain,external,v.toc_count.max(0),clean(v.chrome),clean(v.profile)])?;
            tx.last_insert_rowid()
        };
        tx.execute("UPDATE projects SET stage='source',status='toc_ready',last_error='',updated_at=CURRENT_TIMESTAMP WHERE id=?",[v.project])?;
        tx.commit()?;
        Ok(id)
    }
    pub fn list_sources(&self, project: i64) -> Result<Vec<Value>> {
        let mut out = Vec::new();
        let mut known = BTreeSet::new();
        for row in self.stored_sources(project)? {
            let url = field(&row, "source_url");
            let id = source_url_identity(url)?;
            if known.insert(if id.is_empty() { clean(url).into() } else { id }) {
                out.push(row);
            }
        }
        let found=one(&self.conn,"SELECT source_url,source_domain,scanned_at FROM rulate_source_discovery WHERE project_id=? AND scan_status='found' AND TRIM(source_url)<>'' ORDER BY scanned_at DESC,id DESC LIMIT 1",[project])?;
        if !found.is_null() {
            let url = normalize_source_url(field(&found, "source_url"))?;
            let id = source_url_identity(&url)?;
            if !url.is_empty() && !known.contains(&id) {
                out.push(json!({"id":0,"project_id":project,"source_book_id":0,"source_url":url,"domain":field(&found,"source_domain"),"external_book_id":"","toc_count":0,"chrome_exe":"","profile_dir":"","is_primary":1,"discovered_only":1,"updated_at":field(&found,"scanned_at")}));
            }
        }
        Ok(out)
    }
    pub fn get_source(&self, id: i64) -> Result<Value> {
        one(&self.conn,"SELECT ps.*,scl.catalog_kind,scl.catalog_path AS catalog_db_path,scl.catalog_book_id,scl.catalog_created_at,scl.catalog_cn_title,scl.toc_anchor_count,scl.toc_anchor_hash FROM project_sources ps LEFT JOIN project_source_catalog_links scl ON scl.project_source_id=ps.id WHERE ps.id=?",[id])
    }
    pub fn due_source_checks(&self, now: &str, limit: i64) -> Result<Vec<Value>> {
        let now = clean(now);
        if now.is_empty() {
            return Err("now_utc is required".into());
        }
        query(
            &self.conn,
            r#"SELECT ps.*, p.title_ru AS project_title, p.lifecycle_status
                FROM project_sources ps
                JOIN projects p ON p.id = ps.project_id
                LEFT JOIN project_source_catalog_links scl ON scl.project_source_id = ps.id
                WHERE p.lifecycle_status = 'active'
                  AND scl.project_source_id IS NULL
                  AND ps.auto_check = 1
                  AND ps.source_book_id > 0
                  AND TRIM(ps.source_url) <> ''
                  AND (TRIM(ps.next_check_at) = '' OR ps.next_check_at <= ?)
                ORDER BY
                    CASE WHEN TRIM(ps.next_check_at) = '' THEN 0 ELSE 1 END ASC,
                    ps.next_check_at ASC,
                    ps.last_checked_at ASC,
                    ps.id ASC
                LIMIT ?"#,
            params![now, if limit == 0 { 3 } else { limit.clamp(1, 50) }],
        )
    }
    pub fn source_check_success(
        &mut self,
        id: i64,
        book: i64,
        toc: i64,
        hash: &str,
        new_count: i64,
        checked: &str,
        next: &str,
    ) -> Result<()> {
        require_id(id)?;
        let n = new_count.max(0);
        changed(
            self.conn.execute(
                r#"UPDATE project_sources
                SET source_book_id = CASE WHEN ? > 0 THEN ? ELSE source_book_id END,
                    toc_count = ?,
                    last_checked_at = ?,
                    last_success_at = ?,
                    next_check_at = ?,
                    last_toc_hash = ?,
                    consecutive_errors = 0,
                    last_check_error = '',
                    last_new_chapters = CASE
                        WHEN ? > 0 THEN COALESCE(last_new_chapters, 0) + ?
                        ELSE COALESCE(last_new_chapters, 0)
                    END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?"#,
                params![
                    book,
                    book,
                    toc.max(0),
                    checked,
                    checked,
                    next,
                    hash,
                    n,
                    n,
                    id
                ],
            )?,
            "Источник проекта не найден",
        )
    }
    pub fn source_check_failure(
        &mut self,
        id: i64,
        error: &str,
        checked: &str,
        next: &str,
        count: i64,
    ) -> Result<()> {
        if id <= 0 {
            return Ok(());
        }
        self.conn.execute(
            r#"UPDATE project_sources
                SET last_checked_at = ?,
                    next_check_at = ?,
                    consecutive_errors = ?,
                    last_check_error = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?"#,
            params![
                checked,
                next,
                count.max(1),
                error.chars().take(2000).collect::<String>(),
                id
            ],
        )?;
        Ok(())
    }
    /// Explicit source snapshot import preserves separate original/normalized/edited
    /// representations. Archive identity is checked by the caller before this operation.
    pub fn import_source_snapshots(&mut self, source: i64, items: &[Value]) -> Result<Value> {
        require_id(source)?;
        let mut indexes = BTreeSet::new();
        for item in items {
            let i = item["chapter_index"].as_i64().unwrap_or(0);
            if i <= 0 || !indexes.insert(i) {
                return Err("Некорректный или повторяющийся chapter_index в source-импорте".into());
            }
            if [
                "source_text",
                "normalized_source_text",
                "edited_source_text",
            ]
            .iter()
            .all(|k| clean(field(item, k)).is_empty())
            {
                return Err("Source-глава пуста".into());
            }
        }
        if items.is_empty() {
            return Ok(json!({"imported":0,"stale_translations":0}));
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if tx
            .query_row("SELECT 1 FROM project_sources WHERE id=?", [source], |r| {
                r.get::<_, i64>(0)
            })
            .optional()?
            .is_none()
        {
            return Err("Источник проекта не найден".into());
        }
        let mut stale = 0;
        for item in items {
            let i = item["chapter_index"].as_i64().unwrap();
            let original = field(item, "source_text");
            let normalized = field(item, "normalized_source_text");
            let edited = field(item, "edited_source_text");
            let prior=one(&tx,"SELECT source_text,normalized_source_text,edited_source_text,edited_at,translated_text FROM source_chapters WHERE project_source_id=? AND chapter_index=?",params![source,i])?;
            let old = if !clean(field(&prior, "edited_at")).is_empty() {
                field(&prior, "edited_source_text")
            } else if !field(&prior, "normalized_source_text").is_empty() {
                field(&prior, "normalized_source_text")
            } else {
                field(&prior, "source_text")
            };
            let new = if !edited.is_empty() {
                edited
            } else if !normalized.is_empty() {
                normalized
            } else {
                original
            };
            let is_stale = !prior.is_null()
                && old != new
                && !clean(field(&prior, "translated_text")).is_empty();
            let edited_at = if edited.is_empty() {
                String::new()
            } else {
                tx.query_row("SELECT datetime('now','localtime')", [], |r| {
                    r.get::<_, String>(0)
                })?
            };
            let meta = field(item, "normalization_meta_json");
            let meta = if meta.is_empty() { "{}" } else { meta };
            tx.execute(r#"INSERT INTO source_chapters(
                    project_source_id, chapter_index, chapter_title, chapter_url,
                    source_text, text_len, normalized_source_text, normalized_text_len, normalization_status, normalization_meta_json, normalized_at,
                    edited_source_text, edited_text_len, edited_at, parse_status, parse_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'saved', '')
                ON CONFLICT(project_source_id, chapter_index) DO UPDATE SET
                    chapter_title = CASE WHEN excluded.chapter_title <> '' THEN excluded.chapter_title ELSE source_chapters.chapter_title END,
                    chapter_url = CASE WHEN excluded.chapter_url <> '' THEN excluded.chapter_url ELSE source_chapters.chapter_url END,
                    source_text = excluded.source_text,
                    text_len = excluded.text_len,
                    normalized_source_text = excluded.normalized_source_text,
                    normalized_text_len = excluded.normalized_text_len,
                    normalization_status = excluded.normalization_status,
                    normalization_meta_json = excluded.normalization_meta_json,
                    normalized_at = excluded.normalized_at,
                    edited_source_text = excluded.edited_source_text,
                    edited_text_len = excluded.edited_text_len,
                    edited_at = excluded.edited_at,
                    parse_status = 'saved',
                    parse_error = '',
                    updated_at = CURRENT_TIMESTAMP"#,params![source,i,field(item,"chapter_title"),field(item,"chapter_url"),original,original.chars().count() as i64,normalized,normalized.chars().count() as i64,field(item,"normalization_status"),meta,field(item,"normalized_at"),edited,edited.chars().count() as i64,edited_at])?;
            if is_stale {
                tx.execute("UPDATE source_chapters SET translation_status='stale',updated_at=CURRENT_TIMESTAMP WHERE project_source_id=? AND chapter_index=? AND translated_text<>''",params![source,i])?;
                stale += 1;
            }
        }
        let max = *indexes.last().unwrap();
        tx.execute("UPDATE project_sources SET toc_count=CASE WHEN toc_count<? THEN ? ELSE toc_count END,updated_at=CURRENT_TIMESTAMP WHERE id=?",params![max,max,source])?;
        tx.commit()?;
        Ok(json!({"imported":items.len(),"stale_translations":stale}))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ordinary_legacy_url_identity() {
        assert_eq!(
            normalize_source_url("http://www.ixdzs8.com/read/34/12.html#x").unwrap(),
            "https://ixdzs8.com/read/34/"
        );
        assert_eq!(
            source_url_identity("http://www.example.test:8080/a//b/?x=1#z").unwrap(),
            "example.test/a/b?x=1"
        );
        assert_eq!(
            normalize_source_url("file:///C:/books//a.epub?x=1").unwrap(),
            "file:///C:/books/a.epub"
        );
    }
}
