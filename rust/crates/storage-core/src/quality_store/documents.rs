//! Immutable document identity and canonical source units.
use super::base::{field, path, query, required, sha, time, QualityStore};
use crate::Result;
use fuul_source_core::source_snapshot;
use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
use serde_json::Value;

pub struct SourceSnapshot {
    pub document_id: String,
    pub units: Vec<Value>,
}

pub fn document_id(original_path: &str, source: &str) -> String {
    sha(&format!("{}\0{}", path(original_path), sha(source)))
}

fn insert_units(conn: &Connection, document: &str, units: &[Value], now: f64) -> Result<()> {
    let mut insert = conn.prepare(
        "INSERT OR IGNORE INTO source_units
         (source_unit_id,document_id,unit_index,raw_unit_id,translation_order,
          text_node_index,piece_index,char_start,char_end,dom_path,source_text,
          source_text_hash,unit_kind,classification_reason,classification_confidence,created_at)
         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
    )?;
    for unit in units {
        insert.execute(params![
            required(unit, "source_unit_id")?,
            document,
            unit["unit_index"].as_i64(),
            unit["raw_unit_id"].as_str(),
            unit["translation_order"].as_i64(),
            unit["text_node_index"].as_i64(),
            unit["piece_index"].as_i64(),
            unit["char_start"].as_i64(),
            unit["char_end"].as_i64(),
            unit["dom_path"].as_str(),
            field(unit, "source_text"),
            required(unit, "source_text_hash")?,
            required(unit, "unit_kind")?,
            field(unit, "classification_reason"),
            unit["classification_confidence"].as_f64(),
            now,
        ])?;
    }
    Ok(())
}

impl QualityStore {
    pub fn source_units(&self, document: &str) -> Result<Vec<Value>> {
        query(
            &self.conn,
            "SELECT * FROM source_units WHERE document_id=? ORDER BY unit_index",
            [document],
        )
    }

    pub fn register_source(
        &mut self,
        original_path: &str,
        source: &str,
        now: f64,
    ) -> Result<SourceSnapshot> {
        time(now)?;
        let original_path = path(original_path);
        let source_hash = sha(source);
        let document = document_id(&original_path, source);
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let stored = tx.query_row(
            "SELECT original_path,source_hash,source_content FROM source_documents WHERE document_id=?",
            [&document], |row| Ok((row.get::<_,String>(0)?,row.get::<_,String>(1)?,row.get::<_,String>(2)?))
        ).optional()?;
        if let Some((old_path, old_hash, old_source)) = stored {
            if old_path != original_path || old_hash != source_hash || old_source != source {
                return Err("immutable source document identity mismatch".into());
            }
        } else {
            tx.execute(
                "INSERT INTO source_documents(document_id,original_path,source_hash,source_content,created_at)
                 VALUES (?,?,?,?,?)",
                params![document,original_path,source_hash,source,now],
            )?;
        }
        let count: i64 = tx.query_row(
            "SELECT COUNT(*) FROM source_units WHERE document_id=?",
            [&document],
            |row| row.get(0),
        )?;
        if count == 0 {
            let snapshot = source_snapshot::snapshot(&document, source, &original_path, "");
            let units = snapshot["source_units"]
                .as_array()
                .ok_or("missing source units")?;
            insert_units(&tx, &document, units, now)?;
        }
        let units = query(
            &tx,
            "SELECT * FROM source_units WHERE document_id=? ORDER BY unit_index",
            [&document],
        )?;
        tx.commit()?;
        Ok(SourceSnapshot {
            document_id: document,
            units,
        })
    }
}
