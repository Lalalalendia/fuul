//! Offline account reports. All columns are explicit; no chapter bodies or credentials.
use super::super::base::{one, query};
use crate::{open_read_only, Result};
use fuul_source_core::file_identity::atomic_output;
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    io::{BufWriter, Write},
    path::Path,
};

fn owner(conn: &Connection, account: i64) -> Result<Value> {
    let row = one(
        conn,
        "SELECT login,site_user_id AS rulate_user_id,account_url AS url
         FROM rulate_accounts WHERE id=?1 AND id>0",
        [account],
    )?;
    if row.is_null() {
        return Err("select an existing Rulate account".into());
    }
    Ok(row)
}

const STATISTICS: &str = "
WITH p AS (SELECT id,title_ru,rulate_book_id,lifecycle_status FROM projects WHERE account_id=?1),
daily AS (
 SELECT d.project_id,COUNT(*) AS stat_days,MAX(stat_date) AS last_stat_date,
 SUM(CASE WHEN stat_date=date('now','localtime') THEN income ELSE 0 END) AS income_today,
 SUM(CASE WHEN stat_date BETWEEN date('now','localtime','-6 day') AND date('now','localtime')
     THEN income ELSE 0 END) AS income_7d,
 SUM(CASE WHEN stat_date BETWEEN date('now','localtime','-29 day') AND date('now','localtime')
     THEN income ELSE 0 END) AS income_30d,SUM(income) AS income_all,
 SUM(CASE WHEN stat_date BETWEEN date('now','localtime','-29 day') AND date('now','localtime')
     THEN views ELSE 0 END) AS views_30d,
 SUM(CASE WHEN stat_date BETWEEN date('now','localtime','-29 day') AND date('now','localtime')
     THEN purchases ELSE 0 END) AS purchases_30d,
 SUM(CASE WHEN stat_date BETWEEN date('now','localtime','-29 day') AND date('now','localtime')
     THEN subscriptions ELSE 0 END) AS subscriptions_30d
 FROM rulate_daily_stats d JOIN p ON p.id=d.project_id GROUP BY d.project_id
), api AS (
 SELECT u.project_id,SUM(provider_requests) AS api_requests,SUM(total_tokens) AS api_total_tokens
 FROM project_api_usage u JOIN p ON p.id=u.project_id GROUP BY u.project_id
)
SELECT p.id AS project_id,p.title_ru,p.rulate_book_id,p.lifecycle_status,
 COALESCE(d.stat_days,0) AS stat_days,COALESCE(d.last_stat_date,'') AS last_stat_date,
 COALESCE(d.income_today,0) AS income_today,COALESCE(d.income_7d,0) AS income_7d,
 COALESCE(d.income_30d,0) AS income_30d,COALESCE(d.income_all,0) AS income_all,
 COALESCE(d.views_30d,0) AS views_30d,COALESCE(d.purchases_30d,0) AS purchases_30d,
 COALESCE(d.subscriptions_30d,0) AS subscriptions_30d,
 COALESCE(api.api_requests,0) AS api_requests,COALESCE(api.api_total_tokens,0) AS api_total_tokens,
 COALESCE(s.last_synced_at,'') AS last_synced_at
FROM p LEFT JOIN daily d ON d.project_id=p.id
LEFT JOIN api ON api.project_id=p.id
LEFT JOIN rulate_stats_sync_state s ON s.project_id=p.id
ORDER BY income_30d DESC,p.id";

fn statistics_snapshot(conn: &Connection, account: i64) -> Result<Value> {
    let identity = owner(conn, account)?;
    let rows = query(conn, STATISTICS, [account])?;
    Ok(json!({"account_id":account,"account":identity,"rows":rows}))
}

pub fn statistics(db: &Path, account: i64) -> Result<Value> {
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    let result = statistics_snapshot(&tx, account)?;
    tx.commit()?;
    Ok(result)
}

fn field<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("").trim()
}

fn source_rows(conn: &Connection, account: i64, project: i64, book: i64) -> Result<Vec<Value>> {
    let rows = query(
        conn,
        "SELECT source_url AS url,domain,is_primary AS primary_flag,'linked' AS kind
         FROM project_sources WHERE project_id=?1 ORDER BY is_primary DESC,id",
        [project],
    )?;
    let discovered = query(
        conn,
        "SELECT source_url AS url,source_domain AS domain,0 AS primary_flag,'discovered' AS kind
         FROM rulate_source_discovery WHERE account_id=?1 AND rulate_book_id=?2
         AND scan_status='found'",
        params![account, book],
    )?;
    let mut seen = BTreeSet::new();
    let mut sources = Vec::new();
    for row in rows.into_iter().chain(discovered) {
        let url = field(&row, "url");
        if url.is_empty() || !seen.insert(url.trim_end_matches('/').to_lowercase()) {
            continue;
        }
        let domain = field(&row, "domain");
        let domain = if domain.is_empty() {
            url.split_once("://")
                .map(|(_, rest)| rest.split('/').next().unwrap_or(""))
                .unwrap_or("")
                .to_lowercase()
        } else {
            domain.to_owned()
        };
        sources.push(json!({"url":url,"domain":domain,
            "primary":row["primary_flag"].as_i64().unwrap_or(0)!=0,"kind":row["kind"]}));
    }
    Ok(sources)
}

fn chapter_rows(conn: &Connection, project: i64, book: i64) -> Result<Vec<Value>> {
    let mut rows = query(
        conn,
        "SELECT toc_order AS 'order',rulate_chapter_id,chapter_number AS number,
         chapter_title AS title,chapter_url AS url FROM rulate_chapters
         WHERE project_id=?1 ORDER BY toc_order,rulate_chapter_id",
        [project],
    )?;
    for row in &mut rows {
        if field(row, "url").is_empty() {
            let id = row["rulate_chapter_id"].as_i64().unwrap_or(0);
            if book > 0 && id > 0 {
                row["url"] = json!(format!("https://tl.rulate.ru/book/{book}/{id}"));
            }
        }
    }
    Ok(rows)
}

fn book_record(conn: &Connection, account: i64, row: &Value) -> Result<Value> {
    let project = row["id"].as_i64().ok_or("invalid project")?;
    let book = row["rulate_book_id"].as_i64().ok_or("invalid book")?;
    let sources = source_rows(conn, account, project, book)?;
    let chapters = chapter_rows(conn, project, book)?;
    let count = row["rulate_chapter_count"].as_i64().unwrap_or(0).max(0);
    let complete = count > 0 && count as u64 == chapters.len() as u64;
    let url = field(row, "rulate_url");
    let url = if url.is_empty() {
        format!("https://tl.rulate.ru/book/{book}")
    } else {
        url.to_owned()
    };
    let primary = sources
        .iter()
        .find(|r| r["primary"] == true)
        .or(sources.first());
    Ok(json!({
        "rulate_book_id":book,"title":row["title_ru"],"url":url,
        "source":primary.map(|r|r["url"].clone()),"sources":sources,
        "chapter_count":count,"bookmark_count":row["rulate_bookmark_count"],
        "bookmark_checked_at":row["rulate_bookmark_checked_at"],
        "exported_chapter_count":chapters.len(),"toc_complete":complete,"chapters":chapters
    }))
}

// Stream a book at a time instead of retaining the entire account's TOC in RAM.
fn write_metadata(
    conn: &Connection,
    account: i64,
    now: &str,
    out: &mut impl Write,
) -> Result<Value> {
    let identity = owner(conn, account)?;
    let rows = query(
        conn,
        "SELECT id,rulate_book_id,title_ru,rulate_url,rulate_chapter_count,
         rulate_bookmark_count,rulate_bookmark_checked_at FROM projects WHERE account_id=?1
         ORDER BY rulate_book_id,id",
        [account],
    )?;
    write!(out, "{{\"format\":\"rulate_account_metadata\",\"schema_version\":1,\"exported_at\":{},\"account\":{},\"books\":[\n",
        serde_json::to_string(now)?, serde_json::to_string(&identity)?)?;
    let mut chapters = 0u64;
    let mut incomplete = 0usize;
    for (index, row) in rows.iter().enumerate() {
        let book = book_record(conn, account, row)?;
        chapters = chapters
            .checked_add(
                book["exported_chapter_count"]
                    .as_u64()
                    .ok_or("missing chapter count")?,
            )
            .ok_or("exported chapter count overflow")?;
        if book["toc_complete"] != true {
            incomplete += 1;
        }
        if index != 0 {
            out.write_all(b",\n")?;
        }
        serde_json::to_writer(&mut *out, &book)?;
    }
    writeln!(out,"\n],\"book_count\":{},\"exported_chapter_count\":{chapters},\"books_with_incomplete_toc\":{incomplete}}}",rows.len())?;
    Ok(
        json!({"status":"EXPORTED","account_id":account,"book_count":rows.len(),
        "exported_chapter_count":chapters,"books_with_incomplete_toc":incomplete}),
    )
}

pub fn export(db: &Path, account: i64, requested: &Path, now: &str) -> Result<Value> {
    if !requested.is_absolute()
        || !requested
            .extension()
            .and_then(|s| s.to_str())
            .is_some_and(|s| s.eq_ignore_ascii_case("json"))
    {
        return Err("absolute JSON output required".into());
    }
    let parent = requested
        .parent()
        .ok_or("missing output parent")?
        .canonicalize()?;
    let database = db.canonicalize()?;
    if !parent.is_dir() || parent.starts_with(database.parent().ok_or("missing database parent")?) {
        return Err("export outside the profile directory".into());
    }
    let target = parent.join(requested.file_name().ok_or("missing output name")?);
    let conn = open_read_only(db)?;
    let tx = conn.unchecked_transaction()?;
    let mut receipt = Value::Null;
    atomic_output(&target, |file| {
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            file.set_permissions(std::fs::Permissions::from_mode(0o600))?;
        }
        let mut out = BufWriter::new(file);
        receipt = write_metadata(&tx, account, now, &mut out)?;
        out.flush()?;
        out.get_ref().sync_all()?;
        tx.commit()?;
        Ok(())
    })?;
    Ok(receipt)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> Connection {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE rulate_accounts(id INTEGER,login TEXT,site_user_id INTEGER,account_url TEXT,secret TEXT);
             INSERT INTO rulate_accounts VALUES(1,'first',101,'url','SECRET'),(2,'other',102,'url','SECRET');
             CREATE TABLE projects(id INTEGER,rulate_book_id INTEGER,title_ru TEXT,rulate_url TEXT,
                 rulate_chapter_count INTEGER,rulate_bookmark_count INTEGER,rulate_bookmark_checked_at TEXT,
                 account_id INTEGER,lifecycle_status TEXT);
             INSERT INTO projects VALUES(1,11,'A','',2,NULL,'',1,'archive'),(2,12,'B','',0,0,'',1,'active'),
                 (3,99,'FOREIGN','',1,5,'',2,'active');
             CREATE TABLE project_sources(id INTEGER,project_id INTEGER,source_url TEXT,domain TEXT,is_primary INTEGER);
             INSERT INTO project_sources VALUES(1,1,'https://source.test/a','source.test',1);
             CREATE TABLE rulate_source_discovery(account_id INTEGER,rulate_book_id INTEGER,source_url TEXT,
                 source_domain TEXT,scan_status TEXT);
             INSERT INTO rulate_source_discovery VALUES(1,11,'https://source.test/a/','source.test','found');
             CREATE TABLE rulate_chapters(project_id INTEGER,toc_order INTEGER,rulate_chapter_id INTEGER,
                 chapter_number INTEGER,chapter_title TEXT,chapter_url TEXT,chapter_html TEXT);
             INSERT INTO rulate_chapters VALUES(1,1,7,1,'Chapter 1','','SECRET_BODY');
             CREATE TABLE rulate_daily_stats(project_id INTEGER,stat_date TEXT,income REAL,views INTEGER,
                 purchases INTEGER,subscriptions INTEGER);
             INSERT INTO rulate_daily_stats VALUES(1,date('now','localtime'),2.5,4,1,1),
                 (3,date('now','localtime'),999,999,999,999);
             CREATE TABLE project_api_usage(project_id INTEGER,provider_requests INTEGER,total_tokens INTEGER);
             INSERT INTO project_api_usage VALUES(1,2,100),(1,3,200);
             CREATE TABLE rulate_stats_sync_state(project_id INTEGER,last_synced_at TEXT);",
        ).unwrap();
        db
    }

    #[test]
    fn statistics_excludes_foreign_owner_and_does_not_multiply_daily_and_api_rows() {
        let db = fixture();
        let data = statistics_snapshot(&db, 1).unwrap();
        let rows = data["rows"].as_array().unwrap();
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[0]["income_today"], 2.5);
        assert_eq!(rows[0]["api_requests"], 5);
        assert_eq!(rows[1]["stat_days"], 0);
        assert!(statistics_snapshot(&db, 0).is_err());
    }

    #[test]
    fn export_keeps_archived_books_partial_toc_and_excludes_private_data() {
        let db = fixture();
        let mut out = Vec::new();
        let receipt = write_metadata(&db, 1, "now", &mut out).unwrap();
        let data: Value = serde_json::from_slice(&out).unwrap();
        assert_eq!(receipt["book_count"], 2);
        assert_eq!(data["books_with_incomplete_toc"], 2);
        assert_eq!(data["books"][0]["sources"].as_array().unwrap().len(), 1);
        assert_eq!(
            data["books"][0]["chapters"][0]["url"],
            "https://tl.rulate.ru/book/11/7"
        );
        assert!(data["books"][0]["bookmark_count"].is_null());
        let serialized = String::from_utf8(out).unwrap();
        assert!(!serialized.contains("SECRET"));
        assert!(!serialized.contains("FOREIGN"));
        assert!(write_metadata(&db, 999, "now", &mut Vec::new()).is_err());
    }
}
