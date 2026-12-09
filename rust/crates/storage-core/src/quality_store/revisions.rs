//! Idempotent revision and complete provenance in one transaction.
use super::{
    base::{path, query, sha, time, QualityStore},
    documents::document_id,
    edges,
};
use crate::Result;
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::Value;

pub struct Revision<'a> {
    pub original_path: &'a str,
    pub source: &'a str,
    pub translated: &'a str,
    pub suffix: &'a str,
    pub provider: Option<&'a str>,
    pub document: Option<&'a str>,
    pub provenance: &'a [Value],
    pub quality_status: &'a str,
    pub now: f64,
}

fn quality_status(status: &str) -> Result<()> {
    if !matches!(
        status,
        "pending"
            | "deterministic_accepted"
            | "audit_unavailable"
            | "review_required"
            | "repair_pending_verify"
            | "accepted"
            | "rejected"
            | "error"
    ) {
        return Err("unknown quality status".into());
    }
    Ok(())
}

impl QualityStore {
    pub fn record_revision(&mut self, input: Revision<'_>) -> Result<i64> {
        time(input.now)?;
        quality_status(input.quality_status)?;
        let document = document_id(input.original_path, input.source);
        if let Some(expected) = input.document {
            if expected != document {
                return Err("document ID does not match exact source path/hash".into());
            }
        } else {
            self.register_source(input.original_path, input.source, input.now)?;
        }
        let hash = sha(input.translated);
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let inserted = tx.execute(
            "INSERT OR IGNORE INTO translation_revisions
             (document_id,version_suffix,translation_hash,translated_content,provider_id,quality_status,created_at)
             VALUES (?,?,?,?,?,'pending',?)",
            params![document,input.suffix,hash,input.translated,input.provider,input.now],
        )?;
        let (revision, prior): (i64, String) = tx.query_row(
            "SELECT revision_id,quality_status FROM translation_revisions
             WHERE document_id=? AND version_suffix=? AND translation_hash=?",
            params![document, input.suffix, hash],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )?;
        if !input.provenance.is_empty() {
            edges::replace(&tx, revision, &document, input.provenance, input.now)?;
        }
        if inserted == 1 || prior == "pending" && input.quality_status != "pending" {
            tx.execute(
                "UPDATE translation_revisions SET quality_status=? WHERE revision_id=?",
                params![input.quality_status, revision],
            )?;
        }
        tx.commit()?;
        Ok(revision)
    }

    pub fn set_quality_status(&mut self, revision: i64, status: &str) -> Result<()> {
        quality_status(status)?;
        if self.conn.execute(
            "UPDATE translation_revisions SET quality_status=? WHERE revision_id=?",
            params![status, revision],
        )? != 1
        {
            return Err("translation revision missing".into());
        }
        Ok(())
    }

    pub fn revision(&self, revision: i64) -> Result<Option<Value>> {
        read_revision(&self.conn, revision)
    }

    /// The caller can hold the owned snapshot across provider I/O without
    /// retaining a SQLite transaction or connection.
    pub fn audit_snapshot(&self, revision: i64) -> Result<Option<AuditSnapshot>> {
        let tx = self.conn.unchecked_transaction()?;
        let snapshot = read_snapshot(&tx, revision)?;
        tx.commit()?;
        Ok(snapshot)
    }

    pub fn revisions(&self, original_path: &str) -> Result<Vec<Value>> {
        query(
            &self.conn,
            "SELECT r.*,d.original_path,d.source_hash FROM translation_revisions r
             JOIN source_documents d ON d.document_id=r.document_id WHERE d.original_path=?
             ORDER BY r.revision_id",
            [path(original_path)],
        )
    }
}

pub(super) fn read_revision(conn: &Connection, revision: i64) -> Result<Option<Value>> {
    Ok(query(
        conn,
        "SELECT r.*,d.original_path,d.source_hash,d.source_content FROM translation_revisions r
         JOIN source_documents d ON d.document_id=r.document_id WHERE r.revision_id=?",
        [revision],
    )?
    .into_iter()
    .next())
}

/// A complete, immutable view of one registered revision and its current
/// source units and alignment edges. The row also binds its quality state.
#[derive(Clone, Debug, PartialEq)]
pub struct AuditSnapshot {
    pub(super) revision: i64,
    row: Value,
    units: Vec<Value>,
    provenance: Vec<Value>,
}

impl AuditSnapshot {
    pub fn revision_id(&self) -> i64 {
        self.revision
    }

    pub fn row(&self) -> &Value {
        &self.row
    }

    pub fn units(&self) -> &[Value] {
        &self.units
    }

    pub fn provenance(&self) -> &[Value] {
        &self.provenance
    }
}

pub(super) fn read_snapshot(conn: &Connection, revision: i64) -> Result<Option<AuditSnapshot>> {
    let Some(row) = read_revision(conn, revision)? else {
        return Ok(None);
    };
    let document = row["document_id"]
        .as_str()
        .ok_or("missing audit document")?;
    let path = row["original_path"]
        .as_str()
        .ok_or("missing audit source path")?;
    let source = row["source_content"]
        .as_str()
        .ok_or("missing audit source")?;
    let translated = row["translated_content"]
        .as_str()
        .ok_or("missing audit translation")?;
    if document_id(path, source) != document
        || row["source_hash"] != sha(source)
        || row["translation_hash"] != sha(translated)
    {
        return Err("audit revision identity mismatch".into());
    }
    let units = query(
        conn,
        "SELECT * FROM source_units WHERE document_id=? ORDER BY unit_index",
        [document],
    )?;
    let provenance = edges::read_provenance(conn, revision)?;
    Ok(Some(AuditSnapshot {
        revision,
        row,
        units,
        provenance,
    }))
}
