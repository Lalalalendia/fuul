//! Exact reviewed manual bulk advertisement plan; one target per owner book.
use super::{maintenance::task_review, plan::AdTask, pool};
use crate::{open_read_only, project_store::ProjectStore, Result};
use fuul_source_core::chapter_context::sha;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{collections::BTreeSet, path::Path};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BulkAdRequest {
    pub owners: Vec<i64>,
    pub advertised: Vec<i64>,
    pub position: String,
    pub delay_seconds: f64,
}

fn unique(ids: &[i64], limit: usize) -> bool {
    !ids.is_empty()
        && ids.len() <= limit
        && ids.iter().all(|id| *id > 0)
        && ids.iter().copied().collect::<BTreeSet<_>>().len() == ids.len()
}

impl BulkAdRequest {
    fn validate(&self) -> Result<()> {
        if !unique(&self.owners, 128)
            || !unique(&self.advertised, 4)
            || !matches!(self.position.as_str(), "first" | "last")
            || !self.delay_seconds.is_finite()
            || !(0.0..=120.0).contains(&self.delay_seconds)
        {
            return Err("invalid bulk advertisement request".into());
        }
        Ok(())
    }
}

impl ProjectStore {
    pub fn review_bulk_ads(
        &self,
        account: i64,
        request: &BulkAdRequest,
    ) -> Result<(Vec<AdTask>, Value)> {
        request.validate()?;
        let identity = pool::account(&self.conn, account)?;
        let plan = self.plan_bulk_ads(
            account,
            &request.owners,
            &request.advertised,
            &request.position,
        )?;
        let mut items = Vec::new();
        for task in &plan.tasks {
            let mut item = task_review(self, task)?;
            item["owner"] = json!(task.owner());
            item["book"] = json!(task.book());
            items.push(item);
        }
        let fingerprint = sha(&json!([
            "FUUL_BULK_ADS_V1",
            account,
            identity,
            request.owners,
            request.advertised,
            request.position,
            request.delay_seconds,
            items,
            plan.skipped
        ])
        .to_string());
        Ok((
            plan.tasks,
            json!({"ready":true,"account":account,"site_user":identity["site_user_id"],
                "fingerprint":fingerprint,"items":items,"skipped":plan.skipped}),
        ))
    }
}

pub fn preview_bulk_ads(db: &Path, account: i64, request: &BulkAdRequest) -> Result<Value> {
    let store = ProjectStore {
        conn: open_read_only(db)?,
    };
    let tx = store.conn.unchecked_transaction()?;
    let (_, review) = store.review_bulk_ads(account, request)?;
    tx.commit()?;
    Ok(review)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_bounded_book_selection() {
        let mut request = BulkAdRequest {
            owners: vec![1, 2],
            advertised: vec![3, 4],
            position: "first".into(),
            delay_seconds: 3.0,
        };
        request.validate().unwrap();
        request.owners.push(1);
        assert!(request.validate().is_err());
        request.owners.pop();
        request.advertised.push(0);
        assert!(request.validate().is_err());
        request.advertised.pop();
        request.delay_seconds = f64::NAN;
        assert!(request.validate().is_err());
    }
}
