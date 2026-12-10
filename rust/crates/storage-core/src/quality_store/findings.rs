//! Atomic unresolved finding deduplication and exact source ownership.
use super::{
    base::{canonical, query, required, time, QualityStore},
    revisions::{read_snapshot, AuditSnapshot},
};
use crate::Result;
use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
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

fn insert_findings(
    conn: &Connection,
    revision: i64,
    findings: &[Value],
    now: f64,
) -> Result<Vec<i64>> {
    if findings.is_empty() {
        return Ok(Vec::new());
    }
    let document: String = conn.query_row(
        "SELECT document_id FROM translation_revisions WHERE revision_id=?",
        [revision],
        |row| row.get(0),
    )?;
    let mut ids = Vec::new();
    for item in findings {
        let f = parse(item)?;
        if let Some(unit) = f.unit {
            let owned: bool = conn.query_row(
                "SELECT EXISTS(SELECT 1 FROM source_units WHERE document_id=? AND source_unit_id=?)",
                params![document,unit], |row| row.get(0),
            )?;
            if !owned {
                return Err("finding references foreign source unit".into());
            }
        }
        let existing: Option<i64> = conn.query_row(
            "SELECT finding_id FROM quality_findings WHERE revision_id=? AND resolved_at IS NULL
             AND source_unit_id IS ? AND check_code=? AND severity=? AND message=? AND evidence_json IS ?
             ORDER BY finding_id LIMIT 1",
            params![revision,f.unit,f.code,f.severity,f.message,f.evidence], |row| row.get(0),
        ).optional()?;
        let id = if let Some(id) = existing {
            id
        } else {
            conn.execute(
                "INSERT INTO quality_findings(revision_id,source_unit_id,check_code,severity,message,evidence_json,created_at)
                 VALUES (?,?,?,?,?,?,?)",
                params![revision,f.unit,f.code,f.severity,f.message,f.evidence,now],
            )?;
            conn.last_insert_rowid()
        };
        ids.push(id);
    }
    Ok(ids)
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
        let ids = insert_findings(&tx, revision, findings, now)?;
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

fn audit_findings(audit: &Value) -> Result<Vec<Value>> {
    let mut findings = Vec::new();
    for item in audit["findings"]
        .as_array()
        .ok_or("invalid audit findings")?
    {
        let mut item = item.clone();
        let mut evidence = item["evidence"].as_object().cloned().unwrap_or_default();
        if audit["auditor"].as_object().is_some_and(|o| !o.is_empty()) {
            evidence.insert("auditor".into(), audit["auditor"].clone());
        }
        item["evidence"] = Value::Object(evidence);
        findings.push(item);
    }
    Ok(findings)
}

pub(super) fn audit_status(
    conn: &Connection,
    revision: i64,
    completed: bool,
) -> Result<&'static str> {
    if !completed {
        return Ok("audit_unavailable");
    }
    let unresolved = query(
        conn,
        "SELECT severity FROM quality_findings WHERE revision_id=? AND resolved_at IS NULL",
        [revision],
    )?;
    if unresolved
        .iter()
        .any(|f| matches!(f["severity"].as_str(), Some("high" | "critical")))
    {
        Ok("rejected")
    } else if unresolved
        .iter()
        .any(|f| matches!(f["severity"].as_str(), Some("warning" | "medium")))
    {
        Ok("review_required")
    } else {
        Ok("accepted")
    }
}

pub(super) fn persist_audit(
    conn: &Connection,
    revision: i64,
    audit: &Value,
    now: f64,
) -> Result<Vec<i64>> {
    if audit.is_null() || audit.as_object().is_some_and(|o| o.is_empty()) {
        return Ok(Vec::new());
    }
    let findings = audit_findings(audit)?;
    let ids = insert_findings(conn, revision, &findings, now)?;
    let status = audit_status(conn, revision, audit["completed"] == true)?;
    if conn.execute(
        "UPDATE translation_revisions SET quality_status=? WHERE revision_id=?",
        params![status, revision],
    )? != 1
    {
        return Err("translation revision missing".into());
    }
    Ok(ids)
}

impl QualityStore {
    /// Original unresolved-finding status rules; local persistence is atomic.
    pub fn persist_semantic_audit(
        &mut self,
        revision: i64,
        audit: &Value,
        now: f64,
    ) -> Result<Vec<i64>> {
        time(now)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let ids = persist_audit(&tx, revision, audit, now)?;
        tx.commit()?;
        Ok(ids)
    }

    /// Reject a result if its exact revision, source units, provenance or
    /// quality state changed during the provider call. No stale writes.
    pub fn persist_audit_if_current(
        &mut self,
        expected: &AuditSnapshot,
        audit: &Value,
        now: f64,
    ) -> Result<Option<Vec<i64>>> {
        time(now)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if read_snapshot(&tx, expected.revision)?.as_ref() != Some(expected) {
            return Ok(None);
        }
        // A successful retry supersedes only the previous infrastructure
        // warning; semantic findings and all historical evidence remain.
        if expected.row()["quality_status"] == "audit_unavailable" && audit["completed"] == true {
            tx.execute(
                "UPDATE quality_findings SET resolved_at=?1 WHERE revision_id=?2
                 AND check_code='SEMANTIC_AUDIT_UNAVAILABLE' AND resolved_at IS NULL",
                params![now, expected.revision],
            )?;
        }
        let ids = persist_audit(&tx, expected.revision, audit, now)?;
        tx.commit()?;
        Ok(Some(ids))
    }
}
