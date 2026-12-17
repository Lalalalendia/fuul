//! A scoped single-chapter execution capability borrows the managed writer lease.
use super::{
    erolate_ad_plan as plan, erolate_ad_receipt as receipt, erolate_schema as schema,
    erolate_view as view,
};
use crate::{project_store::base::one, Result};
use fuul_source_core::chapter_context::sha;
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::path::Path;

pub struct AdWrite<'a> {
    main: &'a Connection,
    ledger: Connection,
    proof: receipt::Proof,
    approval: Option<Approval>,
}

struct Approval {
    mode: String,
    expected: String,
    chapter: Option<i64>,
}

enum Admission<'a> {
    FullPlan(&'a str),
    ReviewedTask(&'a Value),
}

fn validate_admission(admission: Admission<'_>, task: &Value, expected: &str) -> Result<()> {
    match admission {
        Admission::FullPlan(fingerprint) if fingerprint == expected => Ok(()),
        Admission::ReviewedTask(original) if original == task => Ok(()),
        _ => Err("Erolate reviewed plan or chapter changed".into()),
    }
}

fn identity(main: &Connection, owner: i64, project: i64, chapter: i64) -> Result<(i64, i64)> {
    let row = one(
        main,
        "SELECT p.rulate_book_id,a.site_user_id,r.chapter_url FROM projects p
         JOIN rulate_accounts a ON a.id=p.account_id
         JOIN rulate_chapters r ON r.project_id=p.id
         WHERE p.id=?1 AND a.id=?2 AND r.rulate_chapter_id=?3",
        params![project, owner, chapter],
    )?;
    let book = row["rulate_book_id"]
        .as_i64()
        .filter(|id| *id > 0)
        .ok_or("invalid Rulate book")?;
    let site = row["site_user_id"]
        .as_i64()
        .filter(|id| *id > 0)
        .ok_or("missing authenticated account binding")?;
    let url = format!("https://tl.rulate.ru/book/{book}/{chapter}");
    let stored = row["chapter_url"].as_str().unwrap_or("").trim();
    if !stored.is_empty() && stored != url {
        return Err("stored Erolate chapter URL changed".into());
    }
    Ok((book, site))
}

fn checked_task(proof: &receipt::Proof) -> Result<()> {
    let url = format!("https://tl.rulate.ru/book/{}/{}", proof.book, proof.chapter);
    let html = proof.task["html"].as_str().ok_or("missing planned HTML")?;
    if proof.task["chapter_url"] != url
        || proof.task["link_id"] != proof.link
        || proof.task["project_id"] != proof.project
        || proof.task["chapter_id"] != proof.chapter
        || proof.task["html_hash"] != sha(html)
        || html.len() > 64 * 1024
    {
        return Err("Erolate task scope or content changed".into());
    }
    Ok(())
}

impl<'a> AdWrite<'a> {
    pub(in crate::project_store) fn prepare(
        root: &Path,
        main: &'a Connection,
        owner: i64,
        link: i64,
        project: i64,
        chapter: i64,
        mode: &str,
        expected: &str,
    ) -> Result<Self> {
        Self::prepare_scoped(
            root,
            main,
            owner,
            link,
            project,
            chapter,
            mode,
            Admission::FullPlan(expected),
        )
    }

    pub(in crate::project_store) fn prepare_task(
        root: &Path,
        main: &'a Connection,
        owner: i64,
        link: i64,
        project: i64,
        chapter: i64,
        mode: &str,
        original: &Value,
    ) -> Result<Self> {
        Self::prepare_scoped(
            root,
            main,
            owner,
            link,
            project,
            chapter,
            mode,
            Admission::ReviewedTask(original),
        )
    }

    fn prepare_scoped(
        root: &Path,
        main: &'a Connection,
        owner: i64,
        link: i64,
        project: i64,
        chapter: i64,
        mode: &str,
        admission: Admission<'_>,
    ) -> Result<Self> {
        let ledger = schema::writable(root, false)?;
        if !schema::ready(&ledger)? {
            return Err("initialize Erolate ledger first".into());
        }
        let (book, site_user) = identity(main, owner, project, chapter)?;
        let scope = matches!(&admission, Admission::ReviewedTask(_)).then_some(chapter);
        let review = plan::scoped_plan(main, &ledger, owner, link, mode, &[project], scope)?;
        if review["site_user"] != site_user {
            return Err("Erolate chapter plan changed".into());
        }
        let task = review["tasks"]
            .as_array()
            .and_then(|rows| rows.iter().find(|row| row["chapter_id"] == chapter))
            .cloned()
            .ok_or("chapter is not an eligible reviewed task")?;
        let expected = review["fingerprint"]
            .as_str()
            .ok_or("missing Erolate fingerprint")?;
        validate_admission(admission, &task, expected)?;
        let proof = receipt::Proof {
            owner,
            site_user,
            book,
            link,
            project,
            chapter,
            task,
            action: String::new(),
            after: Vec::new(),
        };
        checked_task(&proof)?;
        Ok(Self {
            main,
            ledger,
            proof,
            approval: Some(Approval {
                mode: mode.to_owned(),
                expected: expected.to_owned(),
                chapter: scope,
            }),
        })
    }

    pub(in crate::project_store) fn recover(
        root: &Path,
        main: &'a Connection,
        owner: i64,
        link: i64,
        project: i64,
        chapter: i64,
    ) -> Result<Self> {
        let ledger = schema::writable(root, false)?;
        if !schema::ready(&ledger)? {
            return Err("initialize Erolate ledger first".into());
        }
        view::link(&ledger, owner, link)?;
        let proof = receipt::load(&ledger, project, chapter)?;
        let (book, site) = identity(main, owner, project, chapter)?;
        if proof.owner != owner
            || proof.link != link
            || proof.book != book
            || proof.site_user != site
        {
            return Err("Erolate recovery scope changed".into());
        }
        checked_task(&proof)?;
        Ok(Self {
            main,
            ledger,
            proof,
            approval: None,
        })
    }

    pub fn book(&self) -> i64 {
        self.proof.book
    }
    pub fn site_user(&self) -> i64 {
        self.proof.site_user
    }
    pub fn chapter(&self) -> i64 {
        self.proof.chapter
    }
    pub fn url(&self) -> &str {
        self.proof.task["chapter_url"].as_str().unwrap_or("")
    }
    pub fn html(&self) -> &str {
        self.proof.task["html"].as_str().unwrap_or("")
    }

    pub fn prior_verified_hashes(&self) -> Vec<String> {
        self.proof.task["prior_verified_hashes"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|row| row.as_str().map(str::to_owned))
            .collect()
    }

    pub fn begin(&mut self, action: &str, after: Vec<String>) -> Result<()> {
        let approval = self
            .approval
            .as_ref()
            .ok_or("Erolate write already started")?;
        let tx = self
            .ledger
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let review = plan::scoped_plan(
            self.main,
            &tx,
            self.proof.owner,
            self.proof.link,
            &approval.mode,
            &[self.proof.project],
            approval.chapter,
        )?;
        if review["fingerprint"] != approval.expected.as_str()
            || review["site_user"] != self.proof.site_user
        {
            return Err("Erolate approval became stale before write".into());
        }
        let mut proof = self.proof.clone();
        proof.action = action.into();
        proof.after = after;
        receipt::begin(&tx, &proof)?;
        tx.commit()?;
        self.proof = proof;
        self.approval = None;
        Ok(())
    }

    pub fn finish(&mut self, after: &[String]) -> Result<Value> {
        if self.approval.is_some()
            || identity(
                self.main,
                self.proof.owner,
                self.proof.project,
                self.proof.chapter,
            )? != (self.proof.book, self.proof.site_user)
        {
            return Err("Erolate settlement scope changed or missing intent".into());
        }
        let tx = self
            .ledger
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        view::link(&tx, self.proof.owner, self.proof.link)?;
        receipt::finish(&tx, &self.proof, after)?;
        tx.commit()?;
        Ok(json!({
            "status":"VERIFIED","project_id":self.proof.project,"chapter_id":self.proof.chapter,
            "link_id":self.proof.link,"action":self.proof.action,
            "html_hash":self.proof.task["html_hash"]
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn original_task_admission_rejects_revisions_and_new_chapters() {
        let task = json!({"chapter_id":2,"project_id":5,"revision":"original","html":"old"});
        assert!(validate_admission(Admission::ReviewedTask(&task), &task, "new").is_ok());
        let changed = json!({"chapter_id":2,"project_id":5,"revision":"original","html":"changed"});
        let new = json!({"chapter_id":3,"project_id":5,"revision":"original","html":"old"});
        assert!(validate_admission(Admission::ReviewedTask(&task), &changed, "new").is_err());
        assert!(validate_admission(Admission::ReviewedTask(&task), &new, "new").is_err());
        assert!(validate_admission(Admission::FullPlan("stale"), &task, "new").is_err());
    }
}
