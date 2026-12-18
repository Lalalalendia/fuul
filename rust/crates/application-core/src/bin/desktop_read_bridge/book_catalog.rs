//! Local portfolio bridge; China Manager is opened read-only, never imported.
use fuul_storage_core::{project_store::catalog_ops, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    io::{self, BufRead, Read},
    path::{Path, PathBuf},
    time::SystemTime,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Selection {
    key: String,
    project_id: i64,
    china_book_id: i64,
    catalog: String,
    catalog_db_path: String,
    catalog_created_at: String,
    catalog_cn_title: String,
    rulate_id: i64,
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Portfolio,
    Details {
        selection: Selection,
    },
    Project {
        selection: Selection,
    },
    Export {
        target: PathBuf,
        selection: Option<Vec<Selection>>,
    },
}

fn checked<'a>(snapshot: &'a Value, selected: &Selection) -> Result<&'a Value> {
    let row = snapshot["books"]
        .as_array()
        .ok_or("missing portfolio")?
        .iter()
        .find(|row| row["key"] == selected.key)
        .ok_or("catalog selection disappeared")?;
    let identity = json!([
        selected.project_id,
        selected.china_book_id,
        selected.catalog,
        selected.catalog_db_path,
        selected.catalog_created_at,
        selected.catalog_cn_title,
        selected.rulate_id
    ]);
    let actual = json!([
        row["project_id"],
        row["china_book_id"],
        row["catalog"],
        row["catalog_db_path"],
        row["catalog_created_at"],
        row["catalog_cn_title"],
        row["rulate_id"]
    ]);
    if actual != identity {
        return Err("catalog identity changed; refresh the list".into());
    }
    Ok(row)
}

fn details(root: &Path, external: Option<&Path>, selection: &Selection) -> Result<Value> {
    let snapshot = catalog_ops::portfolio(root, external)?;
    let row = checked(&snapshot, selection)?;
    let book = catalog_ops::details(
        root,
        selection.china_book_id,
        &selection.catalog,
        external,
        300,
    )?
    .ok_or("catalog book unavailable")?;
    if book["created_at"] != selection.catalog_created_at
        || book["cn_title"].as_str().unwrap_or("") != selection.catalog_cn_title
    {
        return Err("catalog book changed".into());
    }
    Ok(json!({"key":row["key"],"book":book,"toc_limit":300}))
}

fn project(root: &Path, external: Option<&Path>, selection: &Selection) -> Result<Value> {
    let snapshot = catalog_ops::portfolio(root, external)?;
    checked(&snapshot, selection)?;
    let project = catalog_ops::project_owner(root, selection.project_id)?;
    if project["rulate_book_id"] != selection.rulate_id {
        return Err("catalog project identity changed".into());
    }
    Ok(project)
}

fn export(
    root: &Path,
    external: Option<&Path>,
    target: &Path,
    selection: Option<Vec<Selection>>,
) -> Result<Value> {
    if !target.is_absolute() {
        return Err("absolute export path required".into());
    }
    let parent = target
        .parent()
        .ok_or("missing export parent")?
        .canonicalize()?;
    if parent.starts_with(root) {
        return Err("export outside the profile".into());
    }
    let target = parent.join(target.file_name().ok_or("missing output name")?);
    let keys = if let Some(selected) = selection {
        if selected.is_empty() || selected.len() > 10_000 {
            return Err("invalid export selection".into());
        }
        let snapshot = catalog_ops::portfolio(root, external)?;
        let mut unique = BTreeSet::new();
        for row in selected {
            checked(&snapshot, &row)?;
            if !unique.insert(row.key) {
                return Err("duplicate export selection".into());
            }
        }
        Some(unique.into_iter().collect::<Vec<_>>())
    } else {
        None
    };
    let now = chrono::DateTime::<chrono::Utc>::from(SystemTime::now()).to_rfc3339();
    let count = catalog_ops::export(root, &target, external, keys.as_deref(), &now)?;
    Ok(json!({"status":"EXPORTED","count":count}))
}

fn request() -> Result<Request> {
    let mut bytes = Vec::new();
    io::stdin()
        .lock()
        .take(4_194_305)
        .read_until(b'\n', &mut bytes)?;
    if bytes.len() > 4_194_304 || bytes.pop() != Some(b'\n') {
        return Err("missing or oversized catalog request".into());
    }
    Ok(serde_json::from_slice(&bytes)?)
}

pub(super) fn run() -> Result<()> {
    let mut args = std::env::args_os().skip(2);
    let db = PathBuf::from(args.next().ok_or("missing project database")?);
    if !db.is_absolute()
        || !db.is_file()
        || db.file_name().and_then(|n| n.to_str()) != Some("projects.sqlite3")
    {
        return Err("existing absolute project database required".into());
    }
    let db = db.canonicalize()?;
    let root = db.parent().ok_or("missing profile directory")?;
    let external = args.next().map(PathBuf::from);
    if args.next().is_some()
        || external
            .as_ref()
            .is_some_and(|p| !p.is_absolute() || !p.is_file())
    {
        return Err("invalid external catalog path".into());
    }
    let external = external.as_deref();
    let result = match request()? {
        Request::Portfolio => catalog_ops::portfolio(root, external)?,
        Request::Details { selection } => details(root, external, &selection)?,
        Request::Project { selection } => project(root, external, &selection)?,
        Request::Export { target, selection } => export(root, external, &target, selection)?,
    };
    println!("{}", serde_json::to_string(&result)?);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_selection_rejects_reused_catalog_id_and_remote_project_change() {
        let row = json!({"key":"standalone:42","project_id":0,"china_book_id":42,
            "catalog":"standalone","catalog_db_path":"","catalog_created_at":"old",
            "catalog_cn_title":"原著","rulate_id":0});
        let selected: Selection = serde_json::from_value(row.clone()).unwrap();
        let mut snapshot = json!({"books":[row]});
        assert!(checked(&snapshot, &selected).is_ok());
        snapshot["books"][0]["catalog_created_at"] = json!("new");
        assert!(checked(&snapshot, &selected).is_err());
        snapshot["books"][0]["catalog_created_at"] = json!("old");
        snapshot["books"][0]["rulate_id"] = json!(999);
        assert!(checked(&snapshot, &selected).is_err());
    }
}
