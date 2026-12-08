//! Read-only book-first portfolio and JSON export, matching original catalog
//! separation, verified links, review flags and field allowlists.
use super::{clean, json, query, Connection, Path, Result, Value};
use crate::open_read_only;
use fuul_source_core::file_identity::atomic_output;
use regex::Regex;
use std::{
    collections::{BTreeMap, BTreeSet, HashMap},
    fs,
    io::{BufWriter, Write},
    path::PathBuf,
    sync::OnceLock,
};
type Key = (String, i64);
type Books = BTreeMap<Key, Value>;
type Projects = BTreeMap<i64, Value>;
fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn num(v: &Value, k: &str) -> i64 {
    v[k].as_i64().unwrap_or(0)
}
fn first<'a>(values: &[&'a str]) -> &'a str {
    values.iter().copied().find(|v| !v.is_empty()).unwrap_or("")
}
fn set(v: &mut Value, k: &str, x: Value) {
    v[k] = x;
}
fn table(c: &Connection, n: &str) -> Result<bool> {
    Ok(c.query_row(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?",
        [n],
        |r| r.get::<_, i64>(0),
    )? != 0)
}
fn db(path: &Path) -> Result<Option<Connection>> {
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
fn url_parts(raw: &str) -> Option<(String, String, String)> {
    static URL: OnceLock<Regex> = OnceLock::new();
    let raw = clean(raw);
    let c = URL
        .get_or_init(|| {
            Regex::new(r"(?i)^https?://([^/?#]+)([^?#]*)(?:\?([^#]*))?(?:#.*)?$").unwrap()
        })
        .captures(raw)?;
    let authority = c.get(1)?.as_str().rsplit('@').next()?;
    let host = if authority.starts_with('[') {
        authority.split_once(']')?.0.trim_start_matches('[')
    } else {
        authority.split(':').next()?
    };
    if host.is_empty() || host.chars().any(|c| c.is_whitespace()) {
        return None;
    }
    Some((
        host.to_lowercase(),
        c.get(2).map(|m| m.as_str()).unwrap_or("").to_owned(),
        c.get(3).map(|m| m.as_str()).unwrap_or("").to_owned(),
    ))
}
pub fn rulate_id(url: &str) -> i64 {
    let Some((host, path, _)) = url_parts(url) else {
        return 0;
    };
    if !matches!(
        host.trim_end_matches('.'),
        "rulate.ru" | "www.rulate.ru" | "tl.rulate.ru" | "www.tl.rulate.ru"
    ) {
        return 0;
    }
    let Some(n) = path.strip_prefix("/book/") else {
        return 0;
    };
    let n = n.strip_suffix('/').unwrap_or(n);
    if n.is_empty() || !n.bytes().all(|b| b.is_ascii_digit()) {
        return 0;
    }
    n.parse::<i64>().ok().filter(|v| *v > 0).unwrap_or(0)
}
fn source_identity(url: &str) -> String {
    let Some((host, path, query)) = url_parts(url) else {
        return String::new();
    };
    format!(
        "{}{}?{}",
        host.strip_prefix("www.").unwrap_or(&host),
        first(&[path.trim_end_matches('/'), "/"]),
        query
    )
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
fn catalogs(root: &Path, external: Option<&Path>) -> Result<(Books, Vec<String>)> {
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
fn read_projects(root: &Path) -> Result<(Projects, Option<String>)> {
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
    let sql = if table(&c, "project_source_catalog_links")? {
        "SELECT ps.id,ps.project_id,ps.source_book_id,ps.source_url,ps.is_primary,scl.catalog_kind FROM project_sources ps LEFT JOIN project_source_catalog_links scl ON scl.project_source_id=ps.id ORDER BY ps.project_id,ps.is_primary DESC,ps.id"
    } else {
        "SELECT id,project_id,source_book_id,source_url,is_primary,NULL AS catalog_kind FROM project_sources ORDER BY project_id,is_primary DESC,id"
    };
    let mut preferred = BTreeMap::new();
    for row in query(&c, sql, [])? {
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
    for row in query(&c,"SELECT project_source_id,SUM(CASE WHEN text_len>0 THEN 1 ELSE 0 END) AS collected,SUM(CASE WHEN translated_text_len>0 AND translation_status IN ('translated','edited') THEN 1 ELSE 0 END) AS translated FROM source_chapters GROUP BY project_source_id",[])?{
        if let Some(p)=reverse.get(&num(&row,"project_source_id")).and_then(|pid|projects.get_mut(pid)){p["collected"]=json!(num(&row,"collected"));p["translated"]=json!(num(&row,"translated"));}
    }
    for row in query(
        &c,
        "SELECT project_id,COUNT(*) AS total FROM rulate_chapters GROUP BY project_id",
        [],
    )? {
        if let Some(p) = projects.get_mut(&num(&row, "project_id")) {
            p["rulate_in_db"] = json!(num(&row, "total"));
        }
    }
    if table(&c, "boosty_project_settings")? {
        for row in query(&c,"SELECT s.project_id,a.creator_slug FROM boosty_project_settings s JOIN boosty_accounts a ON a.id=s.account_id",[])?{
            if let Some(p)=projects.get_mut(&num(&row,"project_id")){p["boosty_account"]=json!(field(&row,"creator_slug"));}
        }
    }
    if table(&c, "book_catalog_links")? {
        for row in query(&c,"SELECT project_id,catalog_kind,catalog_path,catalog_book_id,catalog_created_at,catalog_cn_title FROM book_catalog_links",[])?{
            if let Some(p)=projects.get_mut(&num(&row,"project_id")){p["explicit_link"]=row;}
        }
    }
    if table(&c, "boosty_posts")? {
        for row in query(&c,"SELECT project_id,COUNT(*) AS total FROM boosty_posts WHERE status='published' AND confirmation_method IN ('browser','manual') GROUP BY project_id",[])?{
            if let Some(p)=projects.get_mut(&num(&row,"project_id")){p["boosty_posts"]=json!(num(&row,"total"));}
        }
    }
    Ok((projects, None))
}
fn links(china: &Books, projects: &Projects) -> (BTreeMap<i64, Key>, BTreeSet<i64>, BTreeSet<Key>) {
    let mut remote: HashMap<i64, BTreeSet<Key>> = HashMap::new();
    for (key, b) in china {
        let rid = rulate_id(field(b, "rulate_url"));
        if rid > 0 {
            remote.entry(rid).or_default().insert(key.clone());
        }
    }
    let mut explicit = BTreeMap::new();
    let mut ambiguous_p = BTreeSet::new();
    let mut ambiguous_b = BTreeSet::new();
    for (pid, p) in projects {
        let l = &p["explicit_link"];
        if !l.is_object() {
            continue;
        }
        let key = (
            field(l, "catalog_kind").to_owned(),
            num(l, "catalog_book_id"),
        );
        let valid = china.get(&key).is_some_and(|b| {
            let rid = rulate_id(field(b, "rulate_url"));
            field(b, "catalog_db_path") == field(l, "catalog_path")
                && field(b, "created_at") == field(l, "catalog_created_at")
                && field(b, "cn_title") == field(l, "catalog_cn_title")
                && (rid == 0 || rid == num(p, "rulate_book_id"))
        });
        if valid {
            explicit.insert(*pid, key);
        } else {
            ambiguous_p.insert(*pid);
            if china.contains_key(&key) {
                ambiguous_b.insert(key);
            }
        }
    }
    let reserved = explicit.values().cloned().collect::<BTreeSet<_>>();
    let mut candidates = BTreeMap::<i64, BTreeSet<Key>>::new();
    for (pid, p) in projects {
        let mut choices = remote
            .get(&num(p, "rulate_book_id"))
            .cloned()
            .unwrap_or_default();
        if let Some(refs) = p["source_refs"].as_array() {
            for r in refs {
                let key = ("full".to_owned(), r[0].as_i64().unwrap_or(0));
                let id = source_identity(r[1].as_str().unwrap_or(""));
                if let Some(b) = china.get(&key) {
                    let identities = b["source_identities"]
                        .as_array()
                        .expect("internal identity list");
                    if !id.is_empty() && identities.iter().any(|x| x.as_str() == Some(id.as_str()))
                    {
                        choices.insert(key);
                    } else if !identities.is_empty() {
                        ambiguous_p.insert(*pid);
                        ambiguous_b.insert(key);
                    }
                }
            }
        }
        if let Some(b) = explicit.get(pid) {
            ambiguous_b.extend(choices.into_iter().filter(|k| k != b));
            continue;
        }
        if choices.len() > 1 || choices.iter().any(|k| reserved.contains(k)) {
            ambiguous_p.insert(*pid);
            ambiguous_b.extend(choices.iter().cloned());
        }
        candidates.insert(*pid, choices);
    }
    let mut counts = BTreeMap::<Key, usize>::new();
    for c in candidates.values() {
        for k in c {
            *counts.entry(k.clone()).or_default() += 1;
        }
    }
    let mut accepted = explicit;
    for (pid, c) in &candidates {
        if c.len() != 1 || ambiguous_p.contains(pid) {
            continue;
        }
        let k = c.first().unwrap();
        if counts[k] != 1 || reserved.contains(k) {
            ambiguous_p.insert(*pid);
            ambiguous_b.insert(k.clone());
        } else {
            accepted.insert(*pid, k.clone());
        }
    }
    for pid in &ambiguous_p {
        if let Some(c) = candidates.get(pid) {
            ambiguous_b.extend(c.iter().cloned());
        }
    }
    (accepted, ambiguous_p, ambiguous_b)
}
fn funnel(root: &Path) -> Result<BTreeMap<(String, String, i64), Value>> {
    let Some(c) = db(&root.join("projects.sqlite3"))? else {
        return Ok(BTreeMap::new());
    };
    if !table(&c, "book_funnel_choices")? {
        return Ok(BTreeMap::new());
    }
    Ok(query(&c,"SELECT catalog_kind,catalog_path,catalog_book_id,catalog_created_at,catalog_cn_title,stage FROM book_funnel_choices",[])?.into_iter().map(|r|((field(&r,"catalog_kind").into(),field(&r,"catalog_path").into(),num(&r,"catalog_book_id")),r)).collect())
}
fn set_funnel(row: &mut Value, choices: &BTreeMap<(String, String, i64), Value>) -> Result<()> {
    let pid = num(row, "project_id");
    let bid = num(row, "china_book_id");
    let selection = if pid > 0 {
        choices.get(&("project".into(), String::new(), pid))
    } else if bid > 0 && !field(row, "catalog").is_empty() {
        choices.get(&(
            field(row, "catalog").into(),
            field(row, "catalog_db_path").into(),
            bid,
        ))
    } else {
        None
    };
    let selection = selection.filter(|s| {
        if pid == 0
            && (field(s, "catalog_created_at") != field(row, "catalog_created_at")
                || field(s, "catalog_cn_title") != field(row, "catalog_cn_title"))
        {
            row["needs_review"] = json!(true);
            false
        } else {
            true
        }
    });
    let explicit = selection.map(|s| field(s, "stage")).unwrap_or("");
    let stage = if pid > 0 {
        if field(row, "lifecycle_status") == "active" {
            "active"
        } else if matches!(explicit, "found" | "selected" | "excluded" | "paused") {
            explicit
        } else {
            "paused"
        }
    } else if !explicit.is_empty() {
        explicit
    } else {
        match field(row, "rulate_status") {
            "taken" => "excluded",
            "mine" => "selected",
            _ => "found",
        }
    };
    let label = match stage {
        "found" => "Найдена",
        "selected" => "Отобрана",
        "active" => "Активная",
        "excluded" => "Не наша",
        "paused" => "Отложена",
        _ => return Err("invalid funnel stage".into()),
    };
    row["funnel_stage"] = json!(stage);
    row["funnel_explicit"] = json!(explicit);
    row["funnel_label"] = json!(label);
    let review = row["needs_review"].as_bool().unwrap_or(false);
    let life = field(row, "lifecycle_status");
    let status = field(row, "rulate_status");
    let next = if stage == "excluded" {
        "Не наша"
    } else if stage == "paused" {
        "Отложена"
    } else if stage == "selected" && pid > 0 {
        "Перевести в активные"
    } else if stage == "found" && pid > 0 {
        "Выбрать этап"
    } else if life == "archive" {
        "Архив"
    } else if review {
        "Сверить связи книг"
    } else if pid == 0 {
        match status {
            "taken" => "Не наша — архив",
            "unknown" => "Проверить регистрацию",
            _ => "Привязать к Rulate",
        }
    } else if matches!(field(row, "catalog"), "standalone" | "external")
        && row["source_linked"] != json!(true)
    {
        "Подключить оглавление China Manager"
    } else if num(row, "collected") == 0 {
        "Собрать главы"
    } else if num(row, "translated") < num(row, "collected") {
        "Перевести главы"
    } else {
        "Проверить публикацию"
    };
    let state = if review {
        "Спорные связи"
    } else if life == "archive" {
        "Архив"
    } else if life == "completed" {
        "Завершена"
    } else if pid > 0 {
        "В работе"
    } else {
        match status {
            "mine" => "Наша, без проекта",
            "free" => "Свободна",
            "taken" => "Не наша",
            _ => "Не проверена",
        }
    };
    row["next_action"] = json!(next);
    row["state_label"] = json!(state);
    Ok(())
}
pub fn portfolio(root: &Path, external: Option<&Path>) -> Result<Value> {
    let (china, mut warnings) = catalogs(root, external)?;
    let (projects, warning) = read_projects(root)?;
    if let Some(w) = warning {
        warnings.push(w);
    }
    let (links, ambiguous_p, ambiguous_b) = links(&china, &projects);
    let linked = links.values().cloned().collect::<BTreeSet<_>>();
    let mut rows = Vec::new();
    let empty = Value::Null;
    for (pid, p) in &projects {
        let key = links.get(pid);
        let b = key.and_then(|k| china.get(k)).unwrap_or(&empty);
        let catalog = key.map(|k| k.0.as_str()).unwrap_or("");
        let toc = num(b, "toc_count");
        rows.push(json!({"key":format!("project:{pid}"),"china_book_id":key.map(|k|k.1).unwrap_or(0),"catalog":catalog,
            "catalog_db_path":field(b,"catalog_db_path"),"catalog_created_at":field(b,"created_at"),"catalog_cn_title":field(b,"cn_title"),"project_id":pid,
            "title":first(&[field(b,"ru_title"),field(p,"title_ru"),field(b,"cn_title")]),"cn_title":field(b,"cn_title"),"rulate_id":num(p,"rulate_book_id"),
            "rulate_status":first(&[field(b,"rulate_status"),"mine"]).to_lowercase(),"lifecycle_status":first(&[field(p,"lifecycle_status"),"active"]).to_lowercase(),
            "account":field(p,"account_login"),"boosty_account":field(p,"boosty_account"),"toc_count":if toc==0{num(p,"rulate_chapter_count")}else{toc},
            "collected":num(p,"collected"),"translated":num(p,"translated"),"rulate_in_db":num(p,"rulate_in_db"),"boosty_posts":num(p,"boosty_posts"),
            "source_url":field(b,"source_url"),"source_linked":num(p,"source_count")!=0,"needs_review":ambiguous_p.contains(pid),
            "origin":if key.is_none(){"Full Cycle App"}else if catalog=="full"{"Обе базы"}else{"Full Cycle + China Manager"}}));
    }
    for (k, b) in &china {
        if linked.contains(k) {
            continue;
        }
        let fallback_title = format!("Книга ('{}', {})", k.0, k.1);
        let toc = num(b, "toc_count");
        rows.push(json!({"key":format!("{}:{}",k.0,k.1),"china_book_id":k.1,"catalog":k.0,
            "catalog_db_path":field(b,"catalog_db_path"),"catalog_created_at":field(b,"created_at"),"catalog_cn_title":field(b,"cn_title"),"project_id":0,
            "title":first(&[field(b,"ru_title"),field(b,"cn_title"),field(b,"en_title"),&fallback_title]),"cn_title":field(b,"cn_title"),
            "rulate_id":rulate_id(field(b,"rulate_url")),"rulate_status":first(&[field(b,"rulate_status"),"unknown"]).to_lowercase(),"lifecycle_status":"candidate",
            "account":"","boosty_account":"","toc_count":if toc==0{num(b,"chapter_count")}else{toc},"collected":0,"translated":0,"rulate_in_db":0,"boosty_posts":0,
            "source_url":field(b,"source_url"),"source_linked":false,"needs_review":ambiguous_b.contains(k),
            "origin":match k.0.as_str(){"full"=>"Каталог Full Cycle","standalone"=>"China Manager",_=>"Внешний China Manager"}}));
    }
    let choices = funnel(root)?;
    for row in &mut rows {
        set_funnel(row, &choices)?;
    }
    rows.sort_by(|a, b| {
        field(a, "title")
            .to_lowercase()
            .cmp(&field(b, "title").to_lowercase())
            .then_with(|| field(a, "key").cmp(field(b, "key")))
    });
    Ok(
        json!({"books":rows,"warnings":warnings,"china_count":china.len(),"project_count":projects.len(),"linked_count":links.len(),"ambiguous_count":ambiguous_p.len()+ambiguous_b.len()}),
    )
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
fn project_fields(v: &Value, keys: &[&str]) -> Value {
    Value::Object(keys.iter().map(|k| ((*k).into(), v[*k].clone())).collect())
}
fn list_fields(v: &Value, keys: &[&str]) -> Value {
    json!(v
        .as_array()
        .map(|a| a
            .iter()
            .map(|row| project_fields(row, keys))
            .collect::<Vec<_>>())
        .unwrap_or_default())
}
pub fn export(
    root: &Path,
    target: &Path,
    external: Option<&Path>,
    keys: Option<&[String]>,
    created: &str,
) -> Result<usize> {
    let parent = target
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    if !target
        .extension()
        .and_then(|s| s.to_str())
        .is_some_and(|s| s.eq_ignore_ascii_case("json"))
        || !parent.is_dir()
    {
        return Err("Choose a .json file in an existing directory".into());
    }
    if external.is_some_and(|p| !p.is_file()) {
        return Err("The selected external China Manager database is unavailable".into());
    }
    let snap = portfolio(root, external)?;
    let books = snap["books"].as_array().ok_or("missing catalog rows")?;
    let found = books
        .iter()
        .map(|b| field(b, "key"))
        .collect::<BTreeSet<_>>();
    if keys.is_some_and(|k| k.iter().any(|v| !found.contains(v.as_str()))) {
        return Err("Catalog changed; refresh before exporting the selection".into());
    }
    let mut count = 0usize;
    atomic_output(target, |file| {
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            file.set_permissions(fs::Permissions::from_mode(0o600))?;
        }
        let mut out = BufWriter::new(file);
        write!(out,"{{\n  \"format\":\"full_cycle_book_catalog_v1\",\n  \"generated_at\":{},\n  \"books\":[\n",serde_json::to_string(created)?)?;
        for b in books {
            if keys.is_some_and(|k| !k.iter().any(|s| s == field(b, "key"))) {
                continue;
            }
            let catalog = field(b, "catalog");
            let bid = num(b, "china_book_id");
            let mut record = json!({"key":field(b,"key"),"project_id":num(b,"project_id"),"catalog":if catalog.is_empty(){Value::Null}else{json!(catalog)},"catalog_book_id":bid,
                "title":field(b,"title"),"funnel_stage":field(b,"funnel_stage"),"rulate_id":num(b,"rulate_id"),"rulate_status":field(b,"rulate_status"),
                "collected_chapters":num(b,"collected"),"translated_chapters":num(b,"translated"),"toc_count":num(b,"toc_count"),"source_url":field(b,"source_url"),"needs_review":b["needs_review"]});
            if !catalog.is_empty() && bid > 0 {
                let d = details(root, bid, catalog, external, i32::MAX as i64)?
                    .ok_or("Catalog book changed during export")?;
                if field(&d, "created_at") != field(b, "catalog_created_at")
                    || field(&d, "cn_title") != field(b, "catalog_cn_title")
                {
                    return Err("Catalog book changed during export".into());
                }
                record["metadata"] = project_fields(
                    &d,
                    &[
                        "cn_title",
                        "ru_title",
                        "en_title",
                        "chapter_count",
                        "rulate_url",
                        "rulate_status",
                        "notes",
                        "created_at",
                        "updated_at",
                        "last_checked_at",
                    ],
                );
                record["sources"] = list_fields(
                    &d["sources"],
                    &[
                        "domain",
                        "book_url",
                        "external_book_id",
                        "chapter_count",
                        "is_primary",
                        "last_scan_status",
                    ],
                );
                record["toc"] = list_fields(
                    &d["toc"],
                    &[
                        "chapter_index",
                        "chapter_title",
                        "chapter_url",
                        "source_url",
                    ],
                );
                record["tags"] = list_fields(
                    &d["tags"],
                    &["raw_value", "lang", "cn_value", "en_value", "ru_value"],
                );
            }
            if count != 0 {
                out.write_all(b",\n")?;
            }
            serde_json::to_writer(&mut out, &record)?;
            count += 1;
        }
        write!(out, "\n  ],\n  \"book_count\":{count}\n}}\n")?;
        out.flush()?;
        out.get_ref().sync_all()?;
        Ok(())
    })?;
    Ok(count)
}
