//! Glossary-only session scope, independent from translation and repair queues.
use super::super::state::Queue;
use crate::Result;
use serde_json::Value;

impl Queue {
    pub fn validate_glossary_session(&self, epub: &str) -> Result<()> {
        self.read(|conn| {
            let debts: bool = conn.query_row(
                "SELECT EXISTS(SELECT 1 FROM translation_debts)",
                [],
                |row| row.get(0),
            )?;
            if debts {
                return Err("translation debts cannot enter a glossary session".into());
            }
            let mut stmt = conn.prepare("SELECT payload,status FROM tasks")?;
            let mut rows = stmt.query([])?;
            let mut active_discovery = false;
            let mut canonization = false;
            while let Some(row) = rows.next()? {
                let payload: Value = serde_json::from_str(&row.get::<_, String>(0)?)?;
                let status: String = row.get(1)?;
                if payload[0] != "glossary_batch_task" {
                    return Err("mixed task types in glossary session".into());
                }
                match payload[3]["phase"].as_str() {
                    Some("discovery") if payload[1] == epub => {
                        active_discovery |= !matches!(status.as_str(), "completed" | "failed");
                    }
                    Some("canonization") if payload[3]["candidates"].is_array() => {
                        canonization = true;
                    }
                    _ => return Err("invalid glossary task scope".into()),
                }
            }
            if active_discovery && canonization {
                return Err("canonization precedes discovery barrier".into());
            }
            Ok(())
        })
    }
}
