//! Original replace_batch_with_results and paid-response retention.
use super::{finalization::{view,Finalization},state::Queue};
use crate::Result;
use fuul_source_core::{chapter_context::sha,epub_import};
use rusqlite::params;
use serde_json::{json,Value};
use std::{collections::HashSet,path::Path};

#[derive(Debug,PartialEq,Eq)]
pub struct BatchSource {
    pub epub: String,
    pub chapters: Vec<(String,String)>,
}

impl BatchSource {
    pub fn load(payload: &Value) -> Result<Self> {
        if payload[0] != "epub_batch" {return Err("not an EPUB batch".into());}
        let epub = payload[1].as_str().filter(|s| !s.is_empty()).ok_or("missing batch EPUB")?;
        let paths = payload[2].as_array().filter(|v| !v.is_empty()).ok_or("empty batch")?;
        let mut seen = HashSet::new();
        let mut chapters = Vec::new();
        for path in paths {
            let path = path.as_str().filter(|s| !s.is_empty()).ok_or("invalid batch chapter")?;
            if !seen.insert(path.replace('\\',"/")) {return Err("duplicate batch chapter".into());}
            let raw = epub_import::read_original_chapter(Path::new(epub),path)?;
            chapters.push((path.to_owned(),raw));
        }
        Ok(Self {epub:epub.to_owned(),chapters})
    }

    pub fn hashes(&self) -> Value {
        json!(self.chapters.iter().map(|(path,source)| json!([path,sha(source)])).collect::<Vec<_>>())
    }
}

fn partition(payload: &Value, parent: &str, successful: &[(String,String)], failed: &[String]) -> Result<()> {
    let chapters = payload[2].as_array().ok_or("invalid batch chapter list")?;
    let paths = chapters.iter().map(Value::as_str).collect::<Option<HashSet<_>>>().ok_or("invalid batch chapter")?;
    let ids = successful.iter().map(|(id,_)| id.as_str()).collect::<HashSet<_>>();
    let actual = successful.iter().map(|(_,path)| path.as_str()).chain(failed.iter().map(String::as_str)).collect::<HashSet<_>>();
    if chapters.len() != paths.len() || ids.len() != successful.len()
        || ids.contains("") || ids.contains(parent)
        || actual.len() != successful.len()+failed.len() || actual != paths
    {
        return Err("batch result must partition the exact original chapter set".into());
    }
    Ok(())
}

impl Queue {
    /// Save a usable paid response before local validation or effects.
    /// This is a private Rust checkpoint, not a legacy Python payload.
    pub fn save_batch_response(&self, expected: &Finalization, source: &BatchSource, raw: &str) -> Result<bool> {
        let old = expected.payload();
        if old[0] != "epub_batch" || !expected.debts().is_empty()
            || !(old[3].is_null() || old[3].is_object())
            || !old[3]["recovery_checkpoint"].is_null()
            || raw.trim().is_empty() || BatchSource::load(old)? != *source
        {
            return Err("invalid fresh batch response".into());
        }
        let mut payload = old.clone();
        let values = payload.as_array_mut().ok_or("invalid batch payload")?;
        values.resize_with(values.len().max(4),|| Value::Null);
        if values[3].is_null() {values[3] = json!({});}
        values[3]["recovery_checkpoint"] = json!({"mode":"batch_html_v1","source_hashes":source.hashes(),"raw_response":raw});
        self.write(|tx| {
            if view(tx,expected.parent(),&expected.worker)?.as_ref() != Some(expected) {return Ok(false);}
            if BatchSource::load(old)? != *source {return Err("batch source changed before commit".into());}
            tx.execute("UPDATE tasks SET payload=? WHERE task_id=?",params![serde_json::to_string(&payload)?,expected.parent()])?;
            Ok(true)
        })
    }

    /// The caller must have validated and registered each successful
    /// chapter in the project. This is only the original queue boundary.
    /// Keep the original in-progress ID and its error history for failures.
    /// IDs are supplied by the manager (no hidden random allocation).
    pub fn replace_batch_results(&self, expected: &Finalization, successful: &[(String,String)], failed: &[String]) -> Result<bool> {
        let payload = expected.payload();
        if payload[0] != "epub_batch" || !expected.debts().is_empty() {
            return Err("invalid owned EPUB batch".into());
        }
        partition(payload,expected.parent(),successful,failed)?;
        let checkpoint = &payload[3]["recovery_checkpoint"];
        if !checkpoint.is_null() && (checkpoint["mode"] != "batch_html_v1"
            || checkpoint["source_hashes"] != BatchSource::load(payload)?.hashes()) {
            return Err("batch checkpoint source changed".into());
        }
        self.write(|tx| {
            if view(tx,expected.parent(),&expected.worker)?.as_ref() != Some(expected) {return Ok(false);}
            if !checkpoint.is_null() && checkpoint["source_hashes"] != BatchSource::load(payload)?.hashes() {
                return Err("batch source changed at result commit".into());
            }
            for (id,chapter) in successful {
                tx.execute("INSERT INTO tasks(task_id,payload,status,task_type) VALUES (?,?,'completed','epub')",
                    params![id,serde_json::to_string(&json!(["epub",payload[1],chapter]))?])?;
            }
            if failed.is_empty() {
                tx.execute("DELETE FROM tasks WHERE task_id=?",[expected.parent()])?;
            } else {
                let (kind,rest) = if failed.len() == 1 {("epub",json!(failed[0]))} else {("epub_batch",json!(failed))};
                tx.execute("UPDATE tasks SET payload=?,task_type=? WHERE task_id=?",
                    params![serde_json::to_string(&json!([kind,payload[1],rest]))?,kind,expected.parent()])?;
            }
            Ok(true)
        })
    }
}

#[cfg(test)]
mod tests;
