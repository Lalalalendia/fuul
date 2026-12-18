//! Python-compatible chapter anchor and append-only local metadata.
use crate::{
    project_store::{normalize_source_url, source_url_identity},
    Result,
};
use fuul_source_core::chapter_context::sha;
use rusqlite::{params, Connection};
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};

type Entry = (i64, String, String);

#[derive(Debug, PartialEq, Eq)]
pub(super) struct Toc {
    pub url: String,
    pub domain: String,
    pub external: String,
    pub entries: Vec<Entry>,
}

fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}

fn http(raw: &str) -> Result<String> {
    let url = normalize_source_url(raw)?;
    if !matches!(url.split(':').next(), Some("http" | "https"))
        || raw.contains('@')
        || raw.chars().any(|c| c.is_control() || c.is_whitespace())
    {
        return Err("invalid HTTP source URL".into());
    }
    Ok(url)
}

fn entries(details: &Value, identity: &str) -> Result<Vec<Entry>> {
    let all = details["toc"].as_array().ok_or("missing TOC")?;
    if all.len() > 20_000 {
        return Err("catalog TOC exceeds supported size".into());
    }
    let mut indexes = BTreeSet::new();
    let mut urls = BTreeSet::new();
    let mut entries = Vec::new();
    for row in all {
        if source_url_identity(field(row, "source_url"))? != identity {
            continue;
        }
        let index = row["chapter_index"]
            .as_i64()
            .ok_or("invalid chapter index")?;
        let title = field(row, "chapter_title");
        let url = field(row, "chapter_url").trim();
        http(url)?;
        if index <= 0 || !indexes.insert(index) || !urls.insert(url) || title.len() > 4096 {
            return Err("invalid or duplicate catalog chapter".into());
        }
        entries.push((index, title.into(), url.into()));
    }
    if entries.is_empty() {
        return Err("selected source has no TOC".into());
    }
    entries.sort_by_key(|r| r.0);
    Ok(entries)
}

pub(super) fn parse(details: &Value, selected: &str) -> Result<Toc> {
    let url = http(selected)?;
    let identity = source_url_identity(&url)?;
    let sources = details["sources"].as_array().ok_or("missing sources")?;
    let source = sources
        .iter()
        .find(|r| field(r, "book_url") == selected)
        .ok_or("selected source changed")?;
    let external = field(source, "external_book_id").trim();
    let domain = url
        .split_once("://")
        .map(|(_, r)| r.split(['/', '?']).next().unwrap_or(""))
        .ok_or("missing source domain")?;
    if external.is_empty() || domain.is_empty() {
        return Err("source identity unavailable".into());
    }
    Ok(Toc {
        domain: domain.into(),
        external: external.into(),
        url,
        entries: entries(details, &identity)?,
    })
}

pub(super) fn hash(entries: &[Entry]) -> Result<String> {
    Ok(sha(&serde_json::to_string(entries)?))
}

pub(super) fn verify(toc: &Toc, anchor: usize, expected: &str) -> Result<()> {
    if anchor == 0 || anchor > toc.entries.len() || hash(&toc.entries[..anchor])? != expected {
        return Err("catalog TOC prefix changed; review required".into());
    }
    Ok(())
}

pub(super) fn local_count(conn: &Connection, source: i64, toc: &Toc) -> Result<usize> {
    let expected: BTreeMap<_, _> = toc.entries.iter().map(|r| (r.0, r.2.as_str())).collect();
    let mut stmt = conn.prepare(
        "SELECT chapter_index,chapter_url FROM source_chapters WHERE project_source_id=?1",
    )?;
    let mut rows = stmt.query([source])?;
    let mut count = 0;
    while let Some(row) = rows.next()? {
        let index: i64 = row.get(0)?;
        let url: String = row.get(1)?;
        if expected.get(&index) != Some(&url.as_str()) {
            return Err("local chapter index/URL differs".into());
        }
        count += 1;
    }
    Ok(count)
}

pub(super) fn append(conn: &Connection, source: i64, toc: &Toc) -> Result<usize> {
    local_count(conn, source, toc)?;
    let mut added = 0;
    for (index, title, url) in &toc.entries {
        added += conn.execute(
            "INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,chapter_url,
             source_text,text_len,parse_status,parse_error) VALUES(?1,?2,?3,?4,'',0,'fuul_toc','')
             ON CONFLICT(project_source_id,chapter_index) DO NOTHING",
            params![source, index, title, url],
        )?;
    }
    Ok(added)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn exact_source_and_append_only_anchor() {
        let url = "https://example.test/book/1";
        let mut book = json!({"sources":[{"book_url":url,"external_book_id":"1"}],
            "toc":[{"source_url":url,"chapter_index":1,"chapter_title":"原文",
                "chapter_url":"https://example.test/book/1/1"}]});
        let first = parse(&book, url).unwrap();
        let fingerprint = hash(&first.entries).unwrap();
        book["toc"].as_array_mut().unwrap().push(json!({"source_url":url,
            "chapter_index":2,"chapter_title":"Next","chapter_url":"https://example.test/book/1/2"}));
        verify(&parse(&book, url).unwrap(), 1, &fingerprint).unwrap();
        book["toc"][0]["chapter_title"] = json!("changed");
        assert!(verify(&parse(&book, url).unwrap(), 1, &fingerprint).is_err());
    }
}
