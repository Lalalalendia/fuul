//! Read-only snapshots of the catalog and project databases.
use super::{
    base::query,
    catalog_model::{field, num, source_identity, Books, Projects},
};
use crate::{open_read_only, Result};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap},
    fs,
    path::{Path, PathBuf},
};

pub(super) fn table(c: &Connection, n: &str) -> Result<bool> {
    Ok(c.query_row(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?",
        [n],
        |r| r.get::<_, i64>(0),
    )? != 0)
}
pub(super) fn db(path: &Path) -> Result<Option<Connection>> {
    if !path.is_file() {
        return Ok(None);
    }
    let c = open_read_only(path)?;
    c.execute_batch("BEGIN")?;
    Ok(Some(c))
}
fn require(c: &Connection, path: &Path, names: &[&str]) -> Result<()> {
    for name in names {
        if !table(c, name)? {
            return Err(format!(
                "Неверная структура базы {}: нет таблицы {name}",
                path.display()
            )
            .into());
        }
    }
    Ok(())
}
fn path_identity(path: &Path) -> Result<String> {
    let p = fs::canonicalize(path)?;
    let s = p.to_str().ok_or("non-Unicode catalog path")?.to_owned();
    #[cfg(windows)]
    {
        return Ok(s.strip_prefix(r"\\?\").unwrap_or(&s).to_lowercase());
    }
    #[cfg(not(windows))]
    {
        Ok(s)
    }
}
fn read_china(path: &Path, kind: &str) -> Result<Option<Books>> {
    let Some(c) = db(path)? else {
        return Ok(None);
    };
    require(&c, path, &["books", "book_toc_entries", "book_sources"])?;
    let counts = query(
        &c,
        "SELECT book_id,COUNT(*) AS total FROM book_toc_entries GROUP BY book_id",
        [],
    )?
    .into_iter()
    .map(|r| (num(&r, "book_id"), num(&r, "total")))
    .collect::<HashMap<_, _>>();
    let mut sources: HashMap<i64, Vec<String>> = HashMap::new();
    for r in query(
        &c,
        "SELECT book_id,book_url FROM book_sources ORDER BY book_id,is_primary DESC,id",
        [],
    )? {
        sources
            .entry(num(&r, "book_id"))
            .or_default()
            .push(field(&r, "book_url").to_owned());
    }
    let identity = if kind == "external" {
        path_identity(path)?
    } else {
        String::new()
    };
    let mut result = Books::new();
    for mut row in query(&c,"SELECT id,cn_title,ru_title,en_title,chapter_count,rulate_url,rulate_status,notes,created_at FROM books ORDER BY id",[])?{
        let id=num(&row,"id");
        let s=sources.get(&id);
        row["toc_count"]=json!(counts.get(&id).copied().unwrap_or(0));
        row["source_url"]=json!(s.and_then(|s|s.first()).map(String::as_str).unwrap_or(""));
        row["source_identities"]=json!(s.map(|s|s.iter().map(|x|source_identity(x)).collect::<BTreeSet<_>>()).unwrap_or_default());
        row["catalog"]=json!(kind);row["catalog_db_path"]=json!(identity);
        result.insert((kind.to_owned(),id),row);
    }
    Ok(Some(result))
}
pub(super) fn catalogs(root: &Path, external: Option<&Path>) -> Result<(Books, Vec<String>)> {
    let full = root.join("source_parser/china_projects.db");
    let standalone = root.join("china_projects.sqlite3");
    let internal = read_china(&full, "full")?;
    let internal_missing = internal.is_none();
    let mut books = internal.unwrap_or_default();
    let other = read_china(&standalone, "standalone")?.unwrap_or_default();
    let other_exists = !other.is_empty();
    books.extend(other);
    let mut warnings = Vec::new();
    let mut external_exists = false;
    if let Some(path) = external {
        if !path.is_file() {
            warnings.push(format!(
                "Выбранная внешняя БД не найдена: {}",
                path.display()
            ));
        } else {
            let ident = path_identity(path)?;
            let standard = [&full, &standalone]
                .iter()
                .any(|p| p.is_file() && path_identity(p).ok().as_deref() == Some(ident.as_str()));
            if !standard {
                let ext = read_china(path, "external")?.unwrap_or_default();
                external_exists = !ext.is_empty();
                books.extend(ext);
            }
        }
    }
    if internal_missing && !other_exists && !external_exists {
        warnings.push(
            "База китайского каталога пока отсутствует; существующие проекты Rulate доступны."
                .to_owned(),
        );
    }
    Ok((books, warnings))
}
pub(super) fn read_projects(root: &Path) -> Result<(Projects, Option<String>)> {
    let path = root.join("projects.sqlite3");
    let Some(c) = db(&path)? else {
        return Ok((
            Projects::new(),
            Some("База Full Cycle App пока отсутствует; каталог первоисточников доступен.".into()),
        ));
    };
    require(
        &c,
        &path,
        &[
            "projects",
            "project_sources",
            "source_chapters",
            "rulate_chapters",
        ],
    )?;
    let mut projects=query(&c,"SELECT p.id,p.title_ru,p.rulate_book_id,p.rulate_url,p.account_id,p.lifecycle_status,p.stage,p.status,p.rulate_chapter_count,COALESCE(a.login,'') AS account_login FROM projects p LEFT JOIN rulate_accounts a ON a.id=p.account_id ORDER BY p.id",[])?.into_iter().map(|r|(num(&r,"id"),r)).collect::<Projects>();
    read_source_counts(&c, &mut projects)?;
    read_publication_metadata(&c, &mut projects)?;
    Ok((projects, None))
}
pub(super) fn funnel(root: &Path) -> Result<BTreeMap<(String, String, i64), Value>> {
    let Some(c) = db(&root.join("projects.sqlite3"))? else {
        return Ok(BTreeMap::new());
    };
    if !table(&c, "book_funnel_choices")? {
        return Ok(BTreeMap::new());
    }
    Ok(query(&c,"SELECT catalog_kind,catalog_path,catalog_book_id,catalog_created_at,catalog_cn_title,stage FROM book_funnel_choices",[])?.into_iter().map(|r|((field(&r,"catalog_kind").into(),field(&r,"catalog_path").into(),num(&r,"catalog_book_id")),r)).collect())
}
pub fn details(
    root: &Path,
    id: i64,
    catalog: &str,
    external: Option<&Path>,
    max_toc: i64,
) -> Result<Option<Value>> {
    if id <= 0 {
        return Ok(None);
    }
    let path: PathBuf = match catalog {
        "full" => root.join("source_parser/china_projects.db"),
        "standalone" => root.join("china_projects.sqlite3"),
        "external" => external.ok_or("external catalog missing")?.to_owned(),
        _ => return Err("Неизвестный каталог исходников".into()),
    };
    let Some(c) = db(&path)? else {
        return Ok(None);
    };
    let Some(mut book) = query(&c, "SELECT * FROM books WHERE id=?", [id])?
        .into_iter()
        .next()
    else {
        return Ok(None);
    };
    book["sources"] = json!(query(
        &c,
        "SELECT * FROM book_sources WHERE book_id=? ORDER BY is_primary DESC,id",
        [id]
    )?);
    book["toc"]=json!(query(&c,"SELECT chapter_index,chapter_title,chapter_url,source_url FROM book_toc_entries WHERE book_id=? ORDER BY chapter_index,id LIMIT ?",[id,max_toc.max(1)])?);
    book["tags"] = if table(&c, "book_tag_links")? {
        json!(query(&c,"SELECT a.raw_value,a.lang,m.cn_value,m.en_value,m.ru_value FROM book_tag_links b JOIN tag_aliases a ON a.id=b.tag_alias_id LEFT JOIN main_tags m ON m.id=a.main_tag_id WHERE b.book_id=? ORDER BY a.raw_value",[id])?)
    } else {
        json!([])
    };
    Ok(Some(book))
}

fn read_source_counts(c: &Connection, projects: &mut Projects) -> Result<()> {
    let sql = if table(c, "project_source_catalog_links")? {
        "SELECT ps.id,ps.project_id,ps.source_book_id,ps.source_url,ps.is_primary,scl.catalog_kind FROM project_sources ps LEFT JOIN project_source_catalog_links scl ON scl.project_source_id=ps.id ORDER BY ps.project_id,ps.is_primary DESC,ps.id"
    } else {
        "SELECT id,project_id,source_book_id,source_url,is_primary,NULL AS catalog_kind FROM project_sources ORDER BY project_id,is_primary DESC,id"
    };
    let mut preferred = BTreeMap::new();
    for row in query(c, sql, [])? {
        let pid = num(&row, "project_id");
        let sid = num(&row, "source_book_id");
        let Some(p) = projects.get_mut(&pid) else {
            continue;
        };
        if sid > 0 && field(&row, "catalog_kind").is_empty() {
            if !p["source_refs"].is_array() {
                p["source_refs"] = json!([]);
            }
            p["source_refs"]
                .as_array_mut()
                .unwrap()
                .push(json!([sid, field(&row, "source_url")]));
        }
        let count = num(p, "source_count") + 1;
        p["source_count"] = json!(count);
        preferred.entry(pid).or_insert(num(&row, "id"));
    }
    let reverse = preferred
        .into_iter()
        .map(|(pid, sid)| (sid, pid))
        .collect::<HashMap<_, _>>();
    for row in query(c,"SELECT project_source_id,SUM(CASE WHEN text_len>0 THEN 1 ELSE 0 END) AS collected,SUM(CASE WHEN translated_text_len>0 AND translation_status IN ('translated','edited') THEN 1 ELSE 0 END) AS translated FROM source_chapters GROUP BY project_source_id",[])?{
        if let Some(p)=reverse.get(&num(&row,"project_source_id")).and_then(|pid|projects.get_mut(pid)){p["collected"]=json!(num(&row,"collected"));p["translated"]=json!(num(&row,"translated"));}
    }
    Ok(())
}

fn read_publication_metadata(c: &Connection, projects: &mut Projects) -> Result<()> {
    for row in query(
        c,
        "SELECT project_id,COUNT(*) AS total FROM rulate_chapters GROUP BY project_id",
        [],
    )? {
        if let Some(p) = projects.get_mut(&num(&row, "project_id")) {
            p["rulate_in_db"] = json!(num(&row, "total"));
        }
    }
    if table(c, "boosty_project_settings")? {
        for row in query(c,"SELECT s.project_id,a.creator_slug FROM boosty_project_settings s JOIN boosty_accounts a ON a.id=s.account_id",[])?{
            if let Some(p)=projects.get_mut(&num(&row,"project_id")){p["boosty_account"]=json!(field(&row,"creator_slug"));}
        }
    }
    if table(c, "book_catalog_links")? {
        for row in query(c,"SELECT project_id,catalog_kind,catalog_path,catalog_book_id,catalog_created_at,catalog_cn_title FROM book_catalog_links",[])?{
            if let Some(p)=projects.get_mut(&num(&row,"project_id")){p["explicit_link"]=row;}
        }
    }
    if table(c, "boosty_posts")? {
        for row in query(c,"SELECT project_id,COUNT(*) AS total FROM boosty_posts WHERE status='published' AND confirmation_method IN ('browser','manual') GROUP BY project_id",[])?{
            if let Some(p)=projects.get_mut(&num(&row,"project_id")){p["boosty_posts"]=json!(num(&row,"total"));}
        }
    }
    Ok(())
}

pub fn project_owner(root: &Path, project: i64) -> Result<Value> {
    let c = db(&root.join("projects.sqlite3"))?.ok_or("project database missing")?;
    let row = super::base::one(
        &c,
        "SELECT id AS project_id,COALESCE(account_id,0) AS account_id,rulate_book_id,
         lifecycle_status FROM projects WHERE id=?1 AND id>0",
        [project],
    )?;
    if row.is_null() {
        return Err("catalog project no longer exists".into());
    }
    Ok(row)
}
