//! Durable automation checkpoints and append-only journal. No execution of jobs.
use super::base::{clean, one, query, ProjectStore};
use crate::Result;
use rusqlite::{
    params, params_from_iter, types::Value as SqlValue, OptionalExtension, TransactionBehavior,
};
use serde_json::{json, Value};

fn plan_json(plan: &[Value]) -> Result<String> {
    if plan.iter().any(|v| !v.is_object()) {
        return Err("automation plan expects objects".into());
    }
    // Caller owns the plan shape and must omit provider credentials.
    Ok(serde_json::to_string(plan)?)
}
fn parse_plan(mut row: Value) -> Value {
    if !row.is_null() {
        let plan =
            serde_json::from_str(row["plan_json"].as_str().unwrap_or("[]")).unwrap_or(json!([]));
        row["plan"] = plan;
    }
    row
}
impl ProjectStore {
    pub fn automation_state(&self, project: i64) -> Result<Value> {
        let row = one(
            &self.conn,
            "SELECT * FROM automation_project_state WHERE project_id=?",
            [project],
        )?;
        Ok(if row.is_null() {
            json!({"project_id":project,"last_auto_chapter_index":0,"last_auto_rulate_id":0,"updated_at":""})
        } else {
            row
        })
    }
    pub fn automation_cursor(&mut self, project: i64, index: i64, rulate: i64) -> Result<()> {
        if project <= 0 || index <= 0 {
            return Ok(());
        }
        self.conn.execute(r#"INSERT INTO automation_project_state(project_id, last_auto_chapter_index, last_auto_rulate_id)
                VALUES (?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    last_auto_chapter_index = CASE
                        WHEN excluded.last_auto_chapter_index > automation_project_state.last_auto_chapter_index
                        THEN excluded.last_auto_chapter_index ELSE automation_project_state.last_auto_chapter_index END,
                    last_auto_rulate_id = CASE
                        WHEN excluded.last_auto_chapter_index >= automation_project_state.last_auto_chapter_index
                        THEN excluded.last_auto_rulate_id ELSE automation_project_state.last_auto_rulate_id END,
                    updated_at = CURRENT_TIMESTAMP"#,params![project,index,rulate.max(0)])?;
        Ok(())
    }
    pub fn create_automation_run(&mut self, plan: &[Value]) -> Result<i64> {
        let plan = plan
            .iter()
            .filter(|v| v.is_object())
            .cloned()
            .collect::<Vec<_>>();
        if plan.is_empty() {
            return Err("Пустой план авторежима".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if tx.query_row("SELECT id FROM automation_runs WHERE status IN ('running','paused','failed') ORDER BY id DESC LIMIT 1",[],|r|r.get::<_,i64>(0)).optional()?.is_some(){return Err("Уже существует незавершённый запуск авторежима".into());}
        tx.execute(r#"INSERT INTO automation_runs(status, current_project_id, current_stage, current_chapter, plan_json, last_error)
                VALUES ('running', 0, 'created', 0, ?, '')"#,[plan_json(&plan)?])?;
        let id = tx.last_insert_rowid();
        tx.commit()?;
        Ok(id)
    }
    pub fn automation_run(&self, id: i64) -> Result<Value> {
        Ok(parse_plan(one(
            &self.conn,
            "SELECT * FROM automation_runs WHERE id=?",
            [id],
        )?))
    }
    pub fn active_automation_run(&self) -> Result<Value> {
        Ok(parse_plan(one(&self.conn,"SELECT * FROM automation_runs WHERE status IN ('running','paused','failed') ORDER BY id DESC LIMIT 1",[])?))
    }
    pub fn automation_runs(&self, limit: i64) -> Result<Vec<Value>> {
        Ok(query(
            &self.conn,
            "SELECT * FROM automation_runs ORDER BY id DESC LIMIT ?",
            [if limit == 0 { 50 } else { limit.clamp(1, 500) }],
        )?
        .into_iter()
        .map(parse_plan)
        .collect())
    }
    pub fn automation_status(&self, id: i64) -> Result<Value> {
        one(
            &self.conn,
            r#"SELECT id, status, current_project_id, current_stage, current_chapter, last_error,
                       created_at, updated_at
                FROM automation_runs
                WHERE id = ?"#,
            [id],
        )
    }
    pub fn update_automation_run(&mut self, id: i64, patch: &Value) -> Result<()> {
        let mut fields = Vec::new();
        let mut args = Vec::new();
        for key in [
            "status",
            "current_project_id",
            "current_stage",
            "current_chapter",
            "plan",
            "last_error",
        ] {
            let v = &patch[key];
            if v.is_null() {
                continue;
            }
            if matches!(key, "current_project_id" | "current_chapter") {
                fields.push(format!("{key}=?"));
                args.push(SqlValue::Integer(
                    v.as_i64().ok_or("integer checkpoint required")?.max(0),
                ));
            } else if key == "plan" {
                fields.push("plan_json=?".into());
                args.push(SqlValue::Text(plan_json(
                    v.as_array().ok_or("invalid plan")?,
                )?));
            } else {
                fields.push(format!("{key}=?"));
                args.push(SqlValue::Text(
                    v.as_str().ok_or("string checkpoint required")?.into(),
                ));
            }
        }
        if fields.is_empty() {
            return Ok(());
        }
        fields.push("updated_at=CURRENT_TIMESTAMP".into());
        args.push(SqlValue::Integer(id));
        self.conn.execute(
            &format!("UPDATE automation_runs SET {} WHERE id=?", fields.join(",")),
            params_from_iter(args),
        )?;
        Ok(())
    }
    pub fn finish_automation_run(&mut self, id: i64, cancelled: bool) -> Result<()> {
        let status = if cancelled { "cancelled" } else { "completed" };
        self.update_automation_run(
            id,
            &json!({"status":status,"current_stage":status,"last_error":""}),
        )
    }
    pub fn append_automation_event(
        &mut self,
        run: i64,
        project: i64,
        stage: &str,
        chapter: i64,
        level: &str,
        message: &str,
    ) -> Result<i64> {
        let message = clean(message);
        if run <= 0 || message.is_empty() {
            return Ok(0);
        }
        let level = clean(level).to_lowercase();
        let level = if level.is_empty() { "info" } else { &level };
        self.conn.execute(r#"INSERT INTO automation_run_events(run_id, project_id, stage, chapter_index, level, message)
                VALUES (?, ?, ?, ?, ?, ?)"#,params![run,project.max(0),clean(stage),chapter.max(0),level,message])?;
        Ok(self.conn.last_insert_rowid())
    }
    pub fn automation_events(
        &self,
        run: i64,
        after: Option<i64>,
        limit: i64,
    ) -> Result<Vec<Value>> {
        if run <= 0 {
            return Ok(vec![]);
        }
        let limit = if limit == 0 {
            1000
        } else {
            limit.clamp(1, 5000)
        };
        if let Some(after) = after {
            query(
                &self.conn,
                r#"SELECT id, run_id, project_id, stage, chapter_index, level, message, created_at
                FROM automation_run_events
                WHERE run_id = ? AND id > ?
                ORDER BY id ASC
                LIMIT ?"#,
                params![run, after.max(0), limit],
            )
        } else {
            query(
                &self.conn,
                r#"SELECT id, run_id, project_id, stage, chapter_index, level, message, created_at
                FROM (
                    SELECT id, run_id, project_id, stage, chapter_index, level, message, created_at
                    FROM automation_run_events
                    WHERE run_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                )
                ORDER BY id ASC"#,
                params![run, limit],
            )
        }
    }
}
