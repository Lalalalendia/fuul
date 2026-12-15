//! Explicit Boosty identities and observed subscription levels.
use crate::{
    project_store::base::{changed, one, query, ProjectStore},
    Result,
};
use fuul_source_core::chapter_context::sha;
use rusqlite::{params, TransactionBehavior};
use serde_json::{json, Value};
use std::{collections::HashSet, path::Path};

fn valid_slug(slug: &str) -> bool {
    !slug.is_empty()
        && slug
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

fn revision(row: &Value) -> String {
    sha(&json!(["FUUL_BOOSTY_ACCOUNT_V1", row]).to_string())
}

pub fn workspace_accounts(db: &Path, root: &Path) -> Result<Value> {
    let store = ProjectStore {
        conn: crate::open_read_only(db)?,
    };
    let tx = store.conn.unchecked_transaction()?;
    let accounts = store.boosty_accounts()?;
    if accounts.len() > 256 {
        return Err("too many Boosty accounts for workspace manager".into());
    }
    let mut rows = Vec::new();
    for row in accounts {
        let id = row["id"].as_i64().ok_or("invalid account ID")?;
        let slug = row["creator_slug"].as_str().ok_or("missing creator")?;
        let native = valid_slug(slug)
            && row["profile_dir"]
                .as_str()
                .is_some_and(|path| Path::new(path) == root.join(format!("boosty_{slug}")));
        let levels = store.boosty_levels(id, true)?;
        if levels.len() > 256 {
            return Err("too many Boosty subscription levels".into());
        }
        rows.push(json!({"id":id,"creator":slug,"native_profile":native,
            "auth_status":row["auth_status"],"revision":revision(&row),
            "levels":levels.iter().map(|level| json!({"id":level["id"],
                "name":level["name"],"price":level["price_text"]})).collect::<Vec<_>>()}));
    }
    tx.commit()?;
    Ok(json!({"accounts":rows}))
}

impl ProjectStore {
    pub fn rebind_boosty_profile(
        &mut self,
        id: i64,
        creator: &str,
        expected: &str,
        profile: &str,
        initialize: impl FnOnce() -> Result<()>,
    ) -> Result<()> {
        if id <= 0 || !valid_slug(creator) || !Path::new(profile).is_absolute() {
            return Err("invalid Boosty profile replacement".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let old = one(&tx, "SELECT * FROM boosty_accounts WHERE id=?", [id])?;
        if old["creator_slug"] != creator
            || revision(&old) != expected
            || old["profile_dir"] == profile
            || !one(
                &tx,
                "SELECT id FROM boosty_accounts WHERE id<>?1 AND profile_dir=?2 COLLATE NOCASE",
                params![id, profile],
            )?
            .is_null()
        {
            return Err("Boosty account changed or target profile already bound".into());
        }
        initialize()?;
        changed(
            tx.execute(
                "UPDATE boosty_accounts SET profile_dir=?1,auth_status='new',
            updated_at=CURRENT_TIMESTAMP WHERE id=?2",
                params![profile, id],
            )?,
            "Boosty profile replacement lost",
        )?;
        tx.commit()?;
        Ok(())
    }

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
        if !valid_slug(slug) || profile.trim().is_empty() {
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
    /// New-account onboarding only. Never change an existing creator's path.
    /// The callback must exclusively initialize the new local profile marker
    /// for the assigned ID; it must not open a browser or another DB transaction.
    /// An initialization failure rolls back the account row. An orphaned
    /// directory after a filesystem/commit failure requires explicit review.
    pub fn register_new_boosty_account(
        &mut self,
        slug: &str,
        profile: &str,
        initialize: impl FnOnce(i64) -> Result<()>,
    ) -> Result<Value> {
        let slug = slug.trim().trim_matches('/');
        if !valid_slug(slug) || !Path::new(profile).is_absolute() {
            return Err("invalid new Boosty creator or absolute profile path".into());
        }
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        if !one(
            &tx,
            "SELECT id FROM boosty_accounts WHERE creator_slug=? COLLATE NOCASE
            OR profile_dir=? COLLATE NOCASE LIMIT 1",
            params![slug, profile],
        )?
        .is_null()
        {
            return Err(
                "Boosty creator or profile already registered; use existing account".into(),
            );
        }
        tx.execute(
            "INSERT INTO boosty_accounts(creator_slug,profile_dir) VALUES(?,?)",
            params![slug, profile],
        )?;
        let id = tx.last_insert_rowid();
        initialize(id)?;
        let row = one(&tx, "SELECT * FROM boosty_accounts WHERE id=?", [id])?;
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

#[cfg(test)]
mod tests;
