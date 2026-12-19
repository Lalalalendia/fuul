//! Explicit local book-funnel decisions. Original catalog databases remain read-only.
use super::session::FixtureWriteSession;
use crate::{
    project_store::{automation_queue, base::one, catalog_ops::portfolio},
    snapshot, Result,
};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

const FIELDS: [&str; 10] = [
    "key",
    "project_id",
    "china_book_id",
    "catalog",
    "catalog_db_path",
    "catalog_created_at",
    "catalog_cn_title",
    "rulate_id",
    "funnel_explicit",
    "lifecycle_status",
];

fn field<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn id(row: &Value, key: &str) -> i64 {
    row[key].as_i64().unwrap_or(0)
}

#[derive(Clone, Debug)]
struct Choice {
    kind: String,
    path: String,
    book: i64,
    created: String,
    title: String,
    previous: String,
    lifecycle: String,
    rulate: i64,
}

impl Choice {
    fn new(row: &Value) -> Result<Self> {
        let project = id(row, "project_id");
        let (kind, path, book, created, title) = if project > 0 {
            ("project", "", project, "", "")
        } else {
            (
                field(row, "catalog"),
                field(row, "catalog_db_path"),
                id(row, "china_book_id"),
                field(row, "catalog_created_at"),
                field(row, "catalog_cn_title"),
            )
        };
        if book <= 0 || !matches!(kind, "project" | "full" | "standalone" | "external") {
            return Err("invalid catalog selection".into());
        }
        Ok(Self {
            kind: kind.into(),
            path: path.into(),
            book,
            created: created.into(),
            title: title.into(),
            previous: field(row, "funnel_explicit").into(),
            lifecycle: field(row, "lifecycle_status").into(),
            rulate: id(row, "rulate_id"),
        })
    }

    fn key(&self) -> (&str, &str, i64) {
        (&self.kind, &self.path, self.book)
    }
}

fn plan(snapshot: &Value, selected: &[Value]) -> Result<Vec<Choice>> {
    if selected.is_empty() || selected.len() > 512 {
        return Err("select 1 to 512 catalog books".into());
    }
    let rows = snapshot["books"].as_array().ok_or("missing catalog")?;
    let indexed: BTreeMap<_, _> = rows.iter().map(|r| (field(r, "key"), r)).collect();
    let mut keys = BTreeSet::new();
    let mut choices = Vec::new();
    for target in selected {
        let key = field(target, "key");
        let row = indexed.get(key).ok_or("catalog selection disappeared")?;
        if !keys.insert(key) || FIELDS.iter().any(|key| target[*key] != row[*key]) {
            return Err("catalog selection changed or duplicated".into());
        }
        choices.push(Choice::new(row)?);
    }
    Ok(choices)
}

fn lifecycle(stage: &str) -> &'static str {
    if stage == "active" {
        "active"
    } else {
        "archive"
    }
}

fn check_choice(conn: &Connection, choice: &Choice) -> Result<()> {
    let old = one(
        conn,
        "SELECT stage,catalog_created_at,catalog_cn_title FROM book_funnel_choices
         WHERE catalog_kind=?1 AND catalog_path=?2 AND catalog_book_id=?3",
        params![choice.kind, choice.path, choice.book],
    )?;
    if field(&old, "stage") != choice.previous {
        return Err("catalog stage changed; refresh".into());
    }
    if !old.is_null()
        && (field(&old, "catalog_created_at") != choice.created
            || field(&old, "catalog_cn_title") != choice.title)
    {
        return Err("catalog identity reused; manual review required".into());
    }
    if choice.kind == "project" {
        let row = one(
            conn,
            "SELECT lifecycle_status,rulate_book_id FROM projects WHERE id=?1",
            [choice.book],
        )?;
        if row.is_null()
            || field(&row, "lifecycle_status") != choice.lifecycle
            || id(&row, "rulate_book_id") != choice.rulate
        {
            return Err("project lifecycle or identity changed".into());
        }
    }
    Ok(())
}

fn changed(choice: &Choice, stage: &str) -> bool {
    choice.previous != stage || (choice.kind == "project" && choice.lifecycle != lifecycle(stage))
}

fn apply(conn: &Connection, choices: &[Choice], stage: &str) -> Result<usize> {
    for choice in choices {
        check_choice(conn, choice)?;
    }
    let mut count = 0;
    for choice in choices.iter().filter(|c| changed(c, stage)) {
        conn.execute(
            "INSERT INTO book_funnel_choices(catalog_kind,catalog_path,catalog_book_id,
             catalog_created_at,catalog_cn_title,stage) VALUES(?1,?2,?3,?4,?5,?6)
             ON CONFLICT(catalog_kind,catalog_path,catalog_book_id) DO UPDATE SET
             stage=excluded.stage,updated_at=CURRENT_TIMESTAMP",
            params![
                choice.kind,
                choice.path,
                choice.book,
                choice.created,
                choice.title,
                stage
            ],
        )?;
        if choice.kind == "project" {
            conn.execute(
                "UPDATE projects SET lifecycle_status=?1,updated_at=CURRENT_TIMESTAMP WHERE id=?2",
                params![lifecycle(stage), choice.book],
            )?;
        }
        count += 1;
    }
    Ok(count)
}

pub(super) fn backup(root: &Path) -> Result<PathBuf> {
    let dir = root.join("book_link_backups");
    if !dir.exists() {
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        builder.create(&dir)?;
    }
    if !dir.is_dir() || dir.canonicalize()? != dir {
        return Err("redirected catalog backup directory".into());
    }
    let nonce = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
    let name = format!("projects_before_funnel_{}_{nonce}", std::process::id());
    let partial = dir.join(format!(".{name}.partial"));
    let target = dir.join(format!("{name}.sqlite3"));
    let result = snapshot::snapshot_one(&root.join("projects.sqlite3"), &partial)
        .and_then(|()| fs::rename(&partial, &target).map_err(Into::into));
    if result.is_err() {
        let _ = fs::remove_file(&partial);
    }
    result?;
    Ok(target)
}

fn check_stage(stage: &str) -> Result<()> {
    if !matches!(
        stage,
        "found" | "selected" | "active" | "excluded" | "paused"
    ) {
        return Err("unknown book funnel stage".into());
    }
    Ok(())
}

pub(super) fn check_queue(conn: &Connection, root: &Path) -> Result<()> {
    automation_queue::require_no_retained_batch(&root.join("projects.sqlite3"))?;
    let active: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM automation_runs WHERE status IN ('running','paused','failed'))",
        [],
        |row| row.get(0),
    )?;
    if active {
        return Err("finish the retained automation queue first".into());
    }
    Ok(())
}

pub(super) fn external_path(input: &Value) -> Result<Option<&Path>> {
    let external = input["external"]
        .as_str()
        .filter(|s| !s.is_empty())
        .map(Path::new);
    if external.is_some_and(|p| !p.is_absolute() || !p.is_file()) {
        return Err("external catalog unavailable".into());
    }
    Ok(external)
}

fn stage_request(input: &Value) -> Result<(&str, Option<&Path>, &[Value])> {
    let stage = input["stage"].as_str().ok_or("missing stage")?;
    check_stage(stage)?;
    let external = external_path(input)?;
    let selected = input["selection"].as_array().ok_or("missing selection")?;
    Ok((stage, external, selected))
}

impl FixtureWriteSession {
    pub fn set_catalog_selection(&mut self, input: &Value) -> Result<Value> {
        if !self.writes_available() || input["consent"] != "SET_BOOK_FUNNEL_STAGE" {
            return Err("catalog write is not admitted".into());
        }
        let (stage, external, selected) = stage_request(input)?;
        let choices = plan(&portfolio(&self.root, external)?, selected)?;
        for choice in &choices {
            check_choice(&self.store.conn, choice)?;
        }
        if !choices.iter().any(|c| changed(c, stage)) {
            return Ok(json!({"saved":true,"changed":0}));
        }
        check_queue(&self.store.conn, &self.root)?;
        let backup_path = backup(&self.root)?;
        let fresh = plan(&portfolio(&self.root, external)?, selected)?;
        if choices
            .iter()
            .map(Choice::key)
            .ne(fresh.iter().map(Choice::key))
        {
            return Err("catalog identity changed during backup".into());
        }
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let count = apply(&tx, &fresh, stage)?;
        tx.commit()?;
        Ok(json!({"saved":true,"changed":count,"backup":backup_path}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn candidate() -> Value {
        json!({"key":"standalone:42","project_id":0,"china_book_id":42,
            "catalog":"standalone","catalog_db_path":"","catalog_created_at":"old",
            "catalog_cn_title":"原著","rulate_id":0,"funnel_explicit":"",
            "lifecycle_status":"candidate"})
    }

    #[test]
    fn selection_is_exact_and_rejects_reused_identity() {
        let row = candidate();
        let mut snap = json!({"books":[row.clone()]});
        assert!(plan(&snap, &[row.clone()]).is_ok());
        assert!(plan(&snap, &[row.clone(), row.clone()]).is_err());
        snap["books"][0]["catalog_created_at"] = json!("new");
        assert!(plan(&snap, &[row]).is_err());
    }

    #[test]
    fn batch_updates_stage_and_lifecycle_without_changing_translation_state() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE book_funnel_choices(catalog_kind TEXT,catalog_path TEXT,
             catalog_book_id INTEGER,catalog_created_at TEXT,catalog_cn_title TEXT,
             stage TEXT,updated_at TEXT,PRIMARY KEY(catalog_kind,catalog_path,catalog_book_id));
             CREATE TABLE projects(id INTEGER,lifecycle_status TEXT,rulate_book_id INTEGER,
             updated_at TEXT,stage TEXT);
             INSERT INTO projects VALUES(1,'active',99,'','translated');",
        )
        .unwrap();
        let original = Choice::new(&candidate()).unwrap();
        let project = Choice::new(&json!({"project_id":1,"rulate_id":99,
            "lifecycle_status":"active","funnel_explicit":""}))
        .unwrap();
        let choices = vec![original, project];
        let tx = conn.unchecked_transaction().unwrap();
        assert_eq!(apply(&tx, &choices, "selected").unwrap(), 2);
        tx.commit().unwrap();
        assert!(apply(&conn, &choices, "active").is_err());
        let row: (String, String) = conn
            .query_row(
                "SELECT lifecycle_status,stage FROM projects WHERE id=1",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .unwrap();
        assert_eq!(row, ("archive".into(), "translated".into()));
    }
}
