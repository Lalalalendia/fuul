use super::base::{clean, require_id, ProjectStore};
use crate::Result;
use rusqlite::{params, OptionalExtension, TransactionBehavior};
use serde_json::{json, Value};
use std::{collections::HashSet, path::Path};
fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
use fuul_source_core::chapter_exchange as exchange;
impl ProjectStore {
    pub fn import_translation_snapshots(&mut self, source: i64, items: &[Value]) -> Result<Value> {
        require_id(source)?;
        let mut seen = HashSet::new();
        for item in items {
            let i = item["chapter_index"].as_i64().unwrap_or(0);
            if i <= 0 || !seen.insert(i) {
                return Err(
                    "Некорректный или повторяющийся chapter_index в translation-импорте".into(),
                );
            }
            if clean(field(item, "translated_text")).is_empty() {
                return Err("Перевод главы пуст".into());
            }
        }
        if items.is_empty() {
            return Ok(json!({"imported":0,"created_source_rows":0}));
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
        let mut missing = 0;
        for item in items {
            let i = item["chapter_index"].as_i64().unwrap();
            let title = field(item, "chapter_title");
            let url = field(item, "chapter_url");
            let exists = tx
                .query_row(
                    "SELECT 1 FROM source_chapters WHERE project_source_id=? AND chapter_index=?",
                    params![source, i],
                    |r| r.get::<_, i64>(0),
                )
                .optional()?
                .is_some();
            if !exists {
                tx.execute("INSERT INTO source_chapters(project_source_id,chapter_index,chapter_title,chapter_url,source_text,text_len,parse_status,parse_error) VALUES(?,?,?,?,'',0,'toc','')",params![source,i,title,url])?;
                missing += 1;
            }
            let status = field(item, "translation_status");
            let status = if status.is_empty() { "edited" } else { status };
            let text = field(item, "translated_text");
            tx.execute(r#"UPDATE source_chapters SET chapter_title=CASE WHEN ?<>'' THEN ? ELSE chapter_title END,
                chapter_url=CASE WHEN ?<>'' THEN ? ELSE chapter_url END,translated_html=?,translated_text=?,translated_text_len=?,
                translation_status=?,translation_error='',translation_source_hash=?,translation_qc_json='{}',translation_quality_status='',
                translation_quality_json='{}',translation_revision_id=0,translated_at=CURRENT_TIMESTAMP,translation_edited_at=?,updated_at=CURRENT_TIMESTAMP
                WHERE project_source_id=? AND chapter_index=?"#,params![title,title,url,url,field(item,"translated_html"),text,text.chars().count() as i64,status,field(item,"translation_source_hash"),field(item,"translation_edited_at"),source,i])?;
        }
        let max = *seen.iter().max().unwrap();
        tx.execute("UPDATE project_sources SET toc_count=CASE WHEN toc_count<? THEN ? ELSE toc_count END,updated_at=CURRENT_TIMESTAMP WHERE id=?",params![max,max,source])?;
        tx.commit()?;
        Ok(json!({"imported":items.len(),"created_source_rows":missing}))
    }
    pub fn export_chapters(
        &self,
        source_id: i64,
        path: &Path,
        kind: &str,
        docx: bool,
        created: &str,
    ) -> Result<Value> {
        let source = self.get_source(source_id)?;
        if source.is_null() {
            return Err("Источник проекта не найден".into());
        }
        let project = self.get_project(source["project_id"].as_i64().unwrap_or(0))?;
        if project.is_null() {
            return Err("Проект источника не найден".into());
        }
        let rows = self.list_chapters(source_id)?;
        if docx {
            exchange::export_docx(path, &project, &source, kind, &rows, created)
        } else {
            exchange::export_zip(path, &project, &source, kind, &rows, created)
        }
    }
    /// Caller owns the profile (offline). Explicit opt-in is required for another source.
    pub fn import_chapters(
        &mut self,
        source_id: i64,
        path: &Path,
        docx: bool,
        allow_other_source: bool,
        edited_at: &str,
    ) -> Result<Value> {
        let source = self.get_source(source_id)?;
        if source.is_null() {
            return Err("Источник проекта не найден".into());
        }
        let planned = if docx {
            exchange::plan_docx(path, &source, &self.list_chapters(source_id)?, edited_at)?
        } else {
            exchange::plan_zip(path, &source, edited_at)?
        };
        if planned["same_source"] != json!(true) && !allow_other_source {
            return Err("Документ относится к другому источнику; требуется подтверждение".into());
        }
        let kind = planned["kind"].as_str().unwrap_or("");
        let rows = planned["payload"]
            .as_array()
            .ok_or("missing exchange payload")?;
        let result = if kind == "source" {
            self.import_source_snapshots(source_id, rows)?
        } else {
            self.import_translation_snapshots(source_id, rows)?
        };
        let mut out = json!({"kind":kind,"chapter_count":rows.len(),"chapter_indexes":planned["chapter_indexes"]});
        if docx {
            out["same_source"] = planned["same_source"].clone();
        }
        out.as_object_mut()
            .unwrap()
            .extend(result.as_object().ok_or("invalid import result")?.clone());
        Ok(out)
    }
}
