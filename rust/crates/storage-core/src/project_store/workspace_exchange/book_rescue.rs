//! Offline Rulate book rescue ZIP, including saved history. No network access.
use super::{files, Scope};
use crate::{open_read_only, project_store::base::one, Result};
use fuul_source_core::{book_text::html_to_text, chapter_context::sha};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs::File, io::Write, path::Path};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

fn text<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn terms(row: &Value, key: &str) -> Vec<String> {
    serde_json::from_str::<Vec<String>>(text(row, key))
        .unwrap_or_default()
        .into_iter()
        .filter(|s| !s.trim().is_empty())
        .collect()
}

fn flag(row: &Value, key: &str) -> bool {
    row[key].as_i64().unwrap_or(0) != 0
}

type Archive = ZipWriter<File>;

fn member(zip: &mut Archive, name: &str, bytes: &[u8]) -> Result<()> {
    zip.start_file(
        name,
        SimpleFileOptions::default().compression_method(CompressionMethod::Deflated),
    )?;
    zip.write_all(bytes)?;
    Ok(())
}

fn cover(conn: &Connection, project: i64, zip: &mut Archive) -> Result<(String, String)> {
    let saved: Option<(String, String, Vec<u8>)> = conn
        .query_row(
            "SELECT extension,sha256,content FROM rulate_book_cover_files WHERE project_id=?1",
            [project],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()?;
    let Some((ext, hash, content)) = saved else {
        return Ok((String::new(), String::new()));
    };
    if !matches!(ext.as_str(), "jpg" | "png" | "gif" | "webp")
        || content.is_empty()
        || content.len() > 12 * 1024 * 1024
        || format!("{:x}", Sha256::digest(&content)) != hash
    {
        return Err("cached Rulate cover is invalid or damaged".into());
    }
    let name = format!("cover.{ext}");
    member(zip, &name, &content)?;
    Ok((name, hash))
}

fn chapters(conn: &Connection, project: i64, zip: &mut Archive) -> Result<(Vec<Value>, usize)> {
    // Preserve current TOC fields and recover missing bodies from history.
    // Stream each body; only the comparatively small manifest remains in memory.
    let mut statement = conn.prepare(
        "WITH ids AS (
          SELECT rulate_chapter_id AS rid FROM rulate_chapters WHERE project_id=?1
          UNION SELECT rulate_chapter_id FROM rulate_rescued_chapters WHERE project_id=?1
         )
         SELECT ids.rid,COALESCE(c.toc_order,r.toc_order) AS toc_order,
         CASE WHEN c.rulate_chapter_id IS NULL THEN r.chapter_number ELSE c.chapter_number END,
         COALESCE(c.chapter_title,r.chapter_title),COALESCE(c.chapter_url,r.chapter_url),
         COALESCE(c.is_paid,r.is_paid),COALESCE(c.is_delayed,r.is_delayed),
         COALESCE(c.sync_status,r.sync_status),COALESCE(c.fetched_at,r.fetched_at),
         COALESCE(c.chapter_html,''),COALESCE(r.chapter_html,''),
         c.rulate_chapter_id IS NOT NULL
         FROM ids
         LEFT JOIN rulate_chapters c ON c.project_id=?1 AND c.rulate_chapter_id=ids.rid
         LEFT JOIN rulate_rescued_chapters r ON r.project_id=?1 AND r.rulate_chapter_id=ids.rid
         ORDER BY toc_order,ids.rid",
    )?;
    let mut rows = statement.query([project])?;
    let mut manifest = Vec::new();
    let mut saved = 0;
    while let Some(row) = rows.next()? {
        let id: i64 = row.get(0)?;
        let order: i64 = row.get(1)?;
        let current: String = row.get(9)?;
        let rescued: String = row.get(10)?;
        let is_current: bool = row.get(11)?;
        let mut status: String = row.get(7)?;
        let html = if current.trim().is_empty() && !rescued.trim().is_empty() {
            if is_current {
                status = "rescued".into();
            }
            &rescued
        } else {
            &current
        };
        let has_text = !html.trim().is_empty();
        let base = format!("chapters/{order:05}-{id}");
        let mut item = json!({
            "rulate_chapter_id":id,"toc_order":order,"number":row.get::<_,Option<i64>>(2)?,
            "title":row.get::<_,String>(3)?,"url":row.get::<_,String>(4)?,
            "is_paid":row.get::<_,i64>(5)?!=0,"is_delayed":row.get::<_,i64>(6)?!=0,
            "sync_status":status,"fetched_at":row.get::<_,String>(8)?,"saved":has_text,
            "html_file":"","text_file":"","html_sha256":""
        });
        if has_text {
            let html_file = format!("{base}.html");
            let text_file = format!("{base}.txt");
            member(zip, &html_file, html.as_bytes())?;
            member(zip, &text_file, html_to_text(html).as_bytes())?;
            item["html_file"] = json!(html_file);
            item["text_file"] = json!(text_file);
            item["html_sha256"] = json!(sha(html));
            saved += 1;
        }
        manifest.push(item);
    }
    Ok((manifest, saved))
}

fn write_archive(conn: &Connection, scope: Scope, path: &Path, timestamp: &str) -> Result<Value> {
    let project = one(
        conn,
        "SELECT * FROM projects WHERE id=?1 AND account_id=?2",
        params![scope.project, scope.account],
    )?;
    if scope.account <= 0
        || scope.project <= 0
        || scope.source != 0
        || project.is_null()
        || project["rulate_book_id"].as_i64().unwrap_or(0) <= 0
    {
        return Err("Rulate export outside selected account/project".into());
    }
    let current_count: i64 = conn.query_row(
        "SELECT COUNT(*) FROM rulate_chapters WHERE project_id=?1",
        [scope.project],
        |r| r.get(0),
    )?;
    let mut zip = ZipWriter::new(File::create(path)?);
    let (cover_file, cover_hash) = cover(conn, scope.project, &mut zip)?;
    let (chapters, saved) = chapters(conn, scope.project, &mut zip)?;
    let missing = chapters.len() - saved;
    let texts_complete = current_count > 0 && missing == 0;
    let metadata_complete =
        flag(&project, "rulate_genres_seen") && flag(&project, "rulate_tags_seen");
    let cover_saved = !cover_file.is_empty();
    let complete = texts_complete && metadata_complete && cover_saved;
    let genres = terms(&project, "rulate_genres_json");
    let tags = terms(&project, "rulate_tags_json");
    let result = json!({
        "chapters_saved":saved,"chapters_missing":missing,"cover_saved":cover_saved,
        "genres":genres.len(),"tags":tags.len(),"complete":complete,
        "texts_complete":texts_complete,"metadata_complete":metadata_complete
    });
    let manifest = json!({
        "version":1,"exported_at":timestamp,
        "book":{
            "rulate_book_id":project["rulate_book_id"],"title":text(&project,"title_ru"),
            "url":text(&project,"rulate_url"),"genres":genres,"tags":tags,
            "genres_verified":flag(&project,"rulate_genres_seen"),
            "tags_verified":flag(&project,"rulate_tags_seen"),
            "metadata_checked_at":text(&project,"rulate_metadata_checked_at"),
            "bookmark_count":project["rulate_bookmark_count"],
            "bookmark_checked_at":text(&project,"rulate_bookmark_checked_at"),
            "cover_url":text(&project,"cover_url"),"cover_file":cover_file,
            "cover_sha256":cover_hash,"site_status":text(&project,"rulate_site_status")
        },
        "current_chapter_count":current_count,"chapter_count_with_history":chapters.len(),
        "chapters_saved":saved,"chapters_missing":missing,"texts_complete":texts_complete,
        "metadata_complete":metadata_complete,"cover_complete":cover_saved,
        "complete":complete,"chapters":chapters
    });
    member(
        &mut zip,
        "manifest.json",
        &serde_json::to_vec_pretty(&manifest)?,
    )?;
    zip.finish()?.sync_all()?;
    Ok(result)
}

pub fn export(root: &Path, scope: Scope, requested: &Path, timestamp: &str) -> Result<Value> {
    let root = files::check_workspace(root)?;
    let conn = open_read_only(&root.join("projects.sqlite3"))?;
    let tx = conn.unchecked_transaction()?;
    let target = files::destination(&root, requested)?;
    let stage = files::Stage::new(&target)?;
    if stage.docx {
        return Err("Rulate book export requires ZIP".into());
    }
    let result = write_archive(&tx, scope, &stage.path, timestamp)?;
    tx.commit()?;
    stage.publish(&target)?;
    Ok(json!({"status":"EXPORTED","kind":"rulate-book","result":result}))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{fs, io::Read, time::SystemTime};

    #[test]
    fn current_and_rescued_texts_preserved_and_missing_reported() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE projects(id INTEGER,account_id INTEGER,rulate_book_id INTEGER);
             INSERT INTO projects VALUES(1,7,229470);
             CREATE TABLE rulate_chapters(project_id INTEGER,rulate_chapter_id INTEGER,toc_order INTEGER,
                chapter_number INTEGER,chapter_title TEXT,chapter_url TEXT,is_paid INTEGER,is_delayed INTEGER,
                sync_status TEXT,fetched_at TEXT,chapter_html TEXT);
             CREATE TABLE rulate_rescued_chapters AS SELECT * FROM rulate_chapters;
             CREATE TABLE rulate_book_cover_files(project_id INTEGER,extension TEXT,sha256 TEXT,content BLOB);
             INSERT INTO rulate_chapters VALUES(1,11,1,1,'A','url',0,0,'toc','',''),
                (1,12,2,2,'B','url',1,0,'saved','','<p>current</p>'),
                (1,13,3,3,'C','url',0,0,'toc','','');
             INSERT INTO rulate_rescued_chapters VALUES(1,11,9,9,'old A','url',0,0,'saved','','<p>rescued</p>'),
                (1,12,2,2,'B','url',0,0,'saved','','old'),
                (1,14,4,4,'D','url',0,0,'saved','','<p>history</p>'),
                (2,15,5,5,'foreign','url',0,0,'saved','','foreign');",
        )
        .unwrap();
        let nonce = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path =
            std::env::temp_dir().join(format!("fuul-rescue-{}-{nonce}.zip", std::process::id()));
        let scope = Scope {
            account: 7,
            project: 1,
            source: 0,
        };
        assert!(write_archive(
            &conn,
            Scope {
                account: 8,
                ..scope
            },
            &path,
            "now"
        )
        .is_err());
        assert!(!path.exists());
        let result = write_archive(&conn, scope, &path, "now").unwrap();
        assert_eq!(result["chapters_saved"], 3);
        assert_eq!(result["chapters_missing"], 1);
        assert_eq!(result["complete"], false);
        let mut archive = zip::ZipArchive::new(File::open(&path).unwrap()).unwrap();
        let mut body = String::new();
        archive
            .by_name("chapters/00001-11.html")
            .unwrap()
            .read_to_string(&mut body)
            .unwrap();
        assert_eq!(body, "<p>rescued</p>");
        body.clear();
        archive
            .by_name("chapters/00002-12.html")
            .unwrap()
            .read_to_string(&mut body)
            .unwrap();
        assert_eq!(body, "<p>current</p>");
        assert!(archive.by_name("chapters/00004-14.html").is_ok());
        assert!(archive.by_name("chapters/00003-13.html").is_err());
        assert!(archive.by_name("chapters/00005-15.html").is_err());
        drop(archive);
        fs::remove_file(path).unwrap();
    }
}
