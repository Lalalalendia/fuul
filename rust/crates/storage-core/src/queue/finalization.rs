//! Coherent, owned recovery snapshot and immutable review staging. This
//! boundary does not mark the EPUB task completed or register publication.
use super::{debt_scope, state::Queue};
use crate::{
    epub_project::{persist, ProjectChapter},
    settings_io, Result,
};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    path::{Path, PathBuf},
};

#[derive(PartialEq)]
pub struct Finalization {
    parent: String,
    pub(super) worker: String,
    payload: Value,
    debts: Vec<Value>,
}

impl Finalization {
    pub fn payload(&self) -> &Value {
        &self.payload
    }

    pub fn debts(&self) -> &[Value] {
        &self.debts
    }

    pub fn parent(&self) -> &str {
        &self.parent
    }

    fn has_local_completion(&self) -> bool {
        !self.debts.is_empty()
            || self.payload[3]["recovery_checkpoint"]["_fuul_primary_complete"] == true
            || self.payload[3]["recovery_checkpoint"]["mode"] == "split_v2"
    }
}

fn debts(conn: &Connection, parent: &str) -> Result<Vec<Value>> {
    let mut statement = conn.prepare(
        "SELECT debt_id,debt_kind,job_id,chapter_path,payload_json,result_json,status
         FROM translation_debts WHERE parent_task_id=? ORDER BY created_at,debt_id",
    )?;
    let mut rows = statement.query([parent])?;
    let mut debts = Vec::new();
    while let Some(row) = rows.next()? {
        let id: String = row.get(0)?;
        let kind: String = row.get(1)?;
        let job: String = row.get(2)?;
        let chapter: String = row.get(3)?;
        let payload: Value = serde_json::from_str(&row.get::<_, String>(4)?)?;
        let result = row.get::<_, Option<String>>(5)?;
        let status: String = row.get(6)?;
        let mut result = result
            .map(|value| serde_json::from_str::<Value>(&value))
            .transpose()?
            .unwrap_or(Value::Null);
        if status == "completed" {
            let hash = debt_scope::scope_hash(parent, &job, &chapter, &payload)?;
            if !result.is_object() || payload["scope_hash"] != hash || result["scope_hash"] != hash
            {
                return Err("INTERNAL_SCOPE_MISMATCH: completed debt provenance".into());
            }
            result["job_id"] = json!(job);
            result["debt_id"] = json!(id);
            result["payload"] = payload.clone();
        }
        debts.push(
            json!({"debt_id":id,"kind":kind,"job_id":job,"chapter_path":chapter,
            "payload":payload,"result":result,"status":status}),
        );
    }
    Ok(debts)
}

pub(super) fn view(conn: &Connection, parent: &str, worker: &str) -> Result<Option<Finalization>> {
    let payload: Option<String> = conn
        .query_row(
            "SELECT payload FROM tasks WHERE task_id=? AND worker_id=? AND status='in_progress'",
            params![parent, worker],
            |row| row.get(0),
        )
        .optional()?;
    let Some(payload) = payload else {
        return Ok(None);
    };
    Ok(Some(Finalization {
        parent: parent.to_owned(),
        worker: worker.to_owned(),
        payload: serde_json::from_str(&payload)?,
        debts: debts(conn, parent)?,
    }))
}

impl Queue {
    /// Capture the task and all its durable debts under the same queue lock.
    pub fn finalization_view(&self, parent: &str, worker: &str) -> Result<Option<Finalization>> {
        self.read(|conn| view(conn, parent, worker))
    }

    /// Keep ownership stable while registering the finished chapter.
    /// The project database/files are separate durable resources, not part
    /// of the in-memory SQLite transaction. A failed stage leaves work
    /// in_progress, and identical replay can finish registration.
    pub fn publish_finalization(
        &self,
        expected: &Finalization,
        input: ProjectChapter<'_>,
    ) -> Result<Option<Value>> {
        self.write(|tx| {
            if view(tx, &expected.parent, &expected.worker)?.as_ref() != Some(expected) {
                return Ok(None);
            }
            if expected.payload[0] != "epub"
                || expected.payload[1].as_str() != Some(input.epub)
                || expected.payload[2].as_str() != Some(input.chapter)
                || input.review["task_id"] != expected.parent
                || input.review["source_hash"] != format!("{:x}", Sha256::digest(input.source.as_bytes()))
                || !expected.has_local_completion()
                || expected.debts.iter().any(|debt| debt["status"] != "completed")
            {
                return Err("invalid owned EPUB finalization scope".into());
            }
            let checkpoint = &expected.payload[3]["recovery_checkpoint"];
            let result = persist(input, (checkpoint["mode"] == "split_v2").then_some(checkpoint))?;
            let changed = tx.execute(
                "UPDATE tasks SET status='completed' WHERE task_id=? AND worker_id=? AND status='in_progress'",
                params![expected.parent, expected.worker],
            )?;
            if changed != 1 {
                return Err("finalization ownership lost".into());
            }
            Ok(Some(result))
        })
    }

    /// The caller owns a private review staging directory. Content-address
    /// the bundle; identical retry is harmless and different existing bytes
    /// are never overwritten. Recheck ownership and exact input before
    /// publishing the staging artifact. No task state or schema changes.
    pub fn stage_review(
        &self,
        expected: &Finalization,
        directory: &Path,
        bundle: &Value,
    ) -> Result<Option<PathBuf>> {
        if bundle["status"] != "READY_FOR_REVIEW"
            || bundle["task_id"] != expected.parent
            || !bundle["html"]
                .as_str()
                .is_some_and(|html| !html.trim().is_empty())
        {
            return Err("invalid review bundle".into());
        }
        self.read(|conn| {
            if view(conn, &expected.parent, &expected.worker)?.as_ref() != Some(expected) {
                return Ok(None);
            }
            if expected
                .debts
                .iter()
                .any(|debt| debt["status"] != "completed")
            {
                return Err("non-completed debt cannot be staged".into());
            }
            Ok(Some(write_review(directory, bundle)?))
        })
    }
}

fn write_review(directory: &Path, bundle: &Value) -> Result<PathBuf> {
    fs::create_dir_all(directory)?;
    let directory = directory.canonicalize()?;
    let bytes = serde_json::to_vec_pretty(bundle)?;
    let hash = format!("{:x}", Sha256::digest(&bytes));
    let path = directory.join(format!("review-{hash}.json"));
    match fs::symlink_metadata(&path) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => {
            if fs::read(&path)? != bytes {
                return Err("existing review artifact content mismatch".into());
            }
        }
        Ok(_) => return Err("review target is not a regular file".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            settings_io::write(&path, bundle)?;
        }
        Err(error) => return Err(error.into()),
    }
    Ok(path)
}
