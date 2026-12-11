//! Conservative book-wide chapter coverage.
use crate::Result;
use fuul_source_core::boosty::canonical_url;
use serde_json::{json, Value};
use std::collections::BTreeSet;

#[derive(Default)]
pub(super) struct Inventory {
    pub ready: BTreeSet<i64>,
    published: BTreeSet<i64>,
    scheduled: BTreeSet<i64>,
    queued: BTreeSet<i64>,
    review: BTreeSet<i64>,
}

fn field<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn remote_valid(row: &Value) -> bool {
    let creator = field(row, "creator_slug");
    !creator.is_empty() && canonical_url(field(row, "remote_url"), creator).is_ok()
}

impl Inventory {
    fn bucket(&mut self, status: &str) -> &mut BTreeSet<i64> {
        match status {
            "published" => &mut self.published,
            "scheduled" => &mut self.scheduled,
            "ready" | "failed" => &mut self.queued,
            _ => &mut self.review,
        }
    }

    pub(super) fn local(&mut self, row: &Value) -> Result<()> {
        let index = row["chapter_index"]
            .as_i64()
            .filter(|n| *n > 0)
            .ok_or("invalid reserved chapter index")?;
        let state = field(row, "status");
        let status = match state {
            "published" | "scheduled"
                if matches!(field(row, "confirmation_method"), "browser" | "manual")
                    && remote_valid(row) =>
            {
                state
            }
            "ready" | "failed" if field(row, "remote_url").is_empty() => state,
            _ => "uncertain",
        };
        self.bucket(status).insert(index);
        Ok(())
    }

    pub(super) fn external(&mut self, row: &Value) -> Result<()> {
        let first = row["first_chapter_index"]
            .as_i64()
            .filter(|n| *n > 0)
            .ok_or("invalid external chapter start")?;
        let last = row["last_chapter_index"]
            .as_i64()
            .filter(|n| *n >= first && *n - first <= 2_000)
            .ok_or("invalid external chapter end")?;
        let state = field(row, "publication_state");
        let status = if field(row, "confirmation_status") == "confirmed"
            && matches!(state, "published" | "scheduled")
            && remote_valid(row)
        {
            state
        } else {
            "uncertain"
        };
        self.bucket(status).extend(first..=last);
        Ok(())
    }

    fn not_on_boosty(&self) -> Vec<i64> {
        self.ready
            .iter()
            .copied()
            .filter(|i| !self.published.contains(i) && !self.scheduled.contains(i))
            .collect()
    }

    fn not_planned(&self) -> Vec<i64> {
        self.not_on_boosty()
            .into_iter()
            .filter(|i| !self.queued.contains(i) && !self.review.contains(i))
            .collect()
    }

    pub(super) fn detail(&self, project: i64) -> Value {
        json!({
            "project_id":project,"ready":self.ready,"published":self.published,
            "scheduled":self.scheduled,"queued":self.queued,"needs_review":self.review,
            "not_on_boosty":self.not_on_boosty(),"not_planned":self.not_planned()
        })
    }

    pub(super) fn overview(&self, book: &Value, pid: i64) -> Value {
        let title = book["title"]
            .as_str()
            .filter(|s| !s.is_empty())
            .map(str::to_owned)
            .unwrap_or_else(|| format!("Книга {pid}"));
        json!({
            "project_id":pid,"title":title,"rulate_book_id":book["rulate_book_id"],
            "available_chapters":self.ready.len(),"planned":self.queued.len(),
            "published":self.published.len(),"scheduled":self.scheduled.len(),
            "uncertain":self.review.len(),"not_on_boosty":self.not_on_boosty().len(),
            "not_planned":self.not_planned().len(),"post_total":book["post_total"]
        })
    }
}
