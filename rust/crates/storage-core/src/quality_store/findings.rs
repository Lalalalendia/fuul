//! Atomic unresolved finding deduplication and exact source ownership.
use super::base::{canonical, query, required, time, QualityStore};
use crate::Result;
use rusqlite::{params, OptionalExtension, TransactionBehavior};
use serde_json::Value;

struct Finding<'a> {
    unit: Option<&'a str>,
    code: &'a str,
    severity: &'a str,
    message: &'a str,
    evidence: Option<String>,
}

fn parse(item: &Value) -> Result<Finding<'_>> {
    let severity = required(item, "severity")?;
    if !matches!(
        severity,
        "info" | "warning" | "medium" | "high" | "critical"
    ) {
        return Err("unknown finding severity".into());
    }
    Ok(Finding {
        unit: item["source_unit_id"].as_str(),
        code: required(item, "code")?,
        severity,
        message: item["message"].as_str().ok_or("missing finding message")?,
        evidence: item
            .get("evidence")
            .filter(|value| !value.is_null())
            .map(canonical),
    })
}

impl QualityStore {
    pub fn add_findings(
        &mut self,
        revision: i64,
        findings: &[Value],
        now: f64,
    ) -> Result<Vec<i64>> {
        time(now)?;
        if findings.is_empty() {
            return Ok(Vec::new());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let document: String = tx.query_row(
            "SELECT document_id FROM translation_revisions WHERE revision_id=?",
            [revision],
            |row| row.get(0),
        )?;
        let mut ids = Vec::new();
        for item in findings {
            let f = parse(item)?;
            if let Some(unit) = f.unit {
                let owned: bool = tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM source_units WHERE document_id=? AND source_unit_id=?)",
                    params![document,unit], |row| row.get(0),
                )?;
                if !owned {
                    return Err("finding references foreign source unit".into());
                }
            }
            let existing: Option<i64> = tx.query_row(
                "SELECT finding_id FROM quality_findings WHERE revision_id=? AND resolved_at IS NULL
                 AND source_unit_id IS ? AND check_code=? AND severity=? AND message=? AND evidence_json IS ?
                 ORDER BY finding_id LIMIT 1",
                params![revision,f.unit,f.code,f.severity,f.message,f.evidence], |row| row.get(0),
            ).optional()?;
            let id = if let Some(id) = existing {
                id
            } else {
                tx.execute(
                    "INSERT INTO quality_findings(revision_id,source_unit_id,check_code,severity,message,evidence_json,created_at)
                     VALUES (?,?,?,?,?,?,?)",
                    params![revision,f.unit,f.code,f.severity,f.message,f.evidence,now],
                )?;
                tx.last_insert_rowid()
            };
            ids.push(id);
        }
        tx.commit()?;
        Ok(ids)
    }

    pub fn findings(&self, revision: i64, unresolved: bool) -> Result<Vec<Value>> {
        let sql = if unresolved {
            "SELECT * FROM quality_findings WHERE revision_id=? AND resolved_at IS NULL ORDER BY finding_id"
        } else {
            "SELECT * FROM quality_findings WHERE revision_id=? ORDER BY finding_id"
        };
        query(&self.conn, sql, [revision])
    }

    pub fn resolve_findings(&mut self, ids: &[i64], now: f64) -> Result<usize> {
        time(now)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let mut changed = 0;
        for id in ids {
            changed += tx.execute("UPDATE quality_findings SET resolved_at=? WHERE finding_id=? AND resolved_at IS NULL",
                params![now,id])?;
        }
        tx.commit()?;
        Ok(changed)
    }
}
