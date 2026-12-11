//! Explicit Boosty identities and observed subscription levels.
use crate::{
    project_store::base::{changed, one, query, ProjectStore},
    Result,
};
use rusqlite::{params, TransactionBehavior};
use serde_json::Value;
use std::collections::HashSet;

impl ProjectStore {
    pub fn boosty_accounts(&self) -> Result<Vec<Value>> {
        query(
            &self.conn,
            "SELECT * FROM boosty_accounts ORDER BY creator_slug COLLATE NOCASE,id",
            [],
        )
    }
    pub fn boosty_account(&self, id: i64) -> Result<Value> {
        one(&self.conn, "SELECT * FROM boosty_accounts WHERE id=?", [id])
    }

    pub fn ensure_boosty_account(&mut self, slug: &str, profile: &str) -> Result<Value> {
        let slug = slug.trim().trim_matches('/');
        if slug.is_empty()
            || !slug
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
            || profile.trim().is_empty()
        {
            return Err("invalid Boosty creator or profile".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        tx.execute("INSERT INTO boosty_accounts(creator_slug,profile_dir) VALUES(?,?)
            ON CONFLICT(creator_slug) DO UPDATE SET profile_dir=excluded.profile_dir,updated_at=CURRENT_TIMESTAMP",
            params![slug,profile])?;
        let row = one(
            &tx,
            "SELECT * FROM boosty_accounts WHERE creator_slug=?",
            [slug],
        )?;
        tx.commit()?;
        Ok(row)
    }
    pub fn boosty_auth_status(&mut self, id: i64, status: &str) -> Result<()> {
        if !matches!(status, "new" | "authorized" | "auth_required" | "failed") {
            return Err("invalid Boosty auth status".into());
        }
        changed(
            self.conn.execute(
                "UPDATE boosty_accounts SET auth_status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                params![status, id],
            )?,
            "unknown Boosty account",
        )
    }
    pub fn boosty_levels(&self, id: i64, active: bool) -> Result<Vec<Value>> {
        query(
            &self.conn,
            "SELECT * FROM boosty_subscription_levels WHERE account_id=?1
            AND (?2=0 OR active=1) ORDER BY sort_order,id",
            params![id, i64::from(active)],
        )
    }
    pub fn replace_boosty_levels(&mut self, id: i64, levels: &[Value]) -> Result<Vec<Value>> {
        let mut seen = HashSet::new();
        let mut rows = Vec::new();
        for (i, row) in levels.iter().enumerate() {
            let name = row["name"].as_str().unwrap_or("").trim();
            if name.is_empty() || !seen.insert(name.to_lowercase()) {
                continue;
            }
            rows.push((
                name,
                row["price_text"].as_str().unwrap_or("").trim(),
                row["remote_key"].as_str().unwrap_or("").trim(),
                row["sort_order"]
                    .as_i64()
                    .filter(|n| *n != 0)
                    .unwrap_or(i64::try_from(i)?),
            ));
        }
        if rows.is_empty() {
            return Err("empty subscription observation".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if one(&tx, "SELECT id FROM boosty_accounts WHERE id=?", [id])?.is_null() {
            return Err("unknown Boosty account".into());
        }
        tx.execute("UPDATE boosty_subscription_levels SET active=0,updated_at=CURRENT_TIMESTAMP WHERE account_id=?",[id])?;
        for (name, price, key, order) in rows {
            tx.execute("INSERT INTO boosty_subscription_levels(account_id,name,price_text,remote_key,sort_order,active,discovered_at)
                VALUES(?,?,?,?,?,1,CURRENT_TIMESTAMP) ON CONFLICT(account_id,name) DO UPDATE SET
                price_text=excluded.price_text,remote_key=excluded.remote_key,sort_order=excluded.sort_order,
                active=1,discovered_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP",params![id,name,price,key,order])?;
        }
        tx.execute("UPDATE boosty_accounts SET last_level_sync_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE id=?",[id])?;
        tx.commit()?;
        self.boosty_levels(id, true)
    }
}
