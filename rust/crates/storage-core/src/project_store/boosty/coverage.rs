//! Protect local and external part numbers and chapter coverage for the entire book.
use crate::{project_store::base::query, Result};
use fuul_source_core::boosty::PlannedPost;
use rusqlite::Connection;
use serde_json::Value;
use std::collections::{BTreeMap, HashSet};

pub(super) struct Coverage {
    existing: BTreeMap<i64, Value>,
    indices: HashSet<i64>,
    external: Vec<Value>,
}
impl Coverage {
    pub fn load(conn: &Connection, project: i64) -> Result<Self> {
        let existing = query(
            conn,
            "SELECT * FROM boosty_posts WHERE project_id=?",
            [project],
        )?
        .into_iter()
        .map(|r| (r["part_number"].as_i64().unwrap_or(0), r))
        .collect();
        let indices = query(
            conn,
            "SELECT pc.chapter_index FROM boosty_post_chapters pc JOIN boosty_posts p
            ON p.id=pc.boosty_post_id WHERE p.project_id=?",
            [project],
        )?
        .into_iter()
        .filter_map(|r| r["chapter_index"].as_i64())
        .collect();
        let external=query(conn,"SELECT part_number,first_chapter_index,last_chapter_index FROM boosty_external_posts WHERE project_id=?",[project])?;
        Ok(Self {
            existing,
            indices,
            external,
        })
    }
    pub fn already(&self, conn: &Connection, post: &PlannedPost) -> Result<bool> {
        let Some(old) = self.existing.get(&post.part_number) else {
            return Ok(false);
        };
        let indices=query(conn,"SELECT chapter_index FROM boosty_post_chapters WHERE boosty_post_id=? ORDER BY position",
            [old["id"].as_i64().ok_or("missing existing part ID")?])?.into_iter().map(|r|r["chapter_index"].as_i64()).collect::<Vec<_>>();
        let current = post
            .chapters
            .iter()
            .map(|c| Some(c.chapter_index))
            .collect::<Vec<_>>();
        if old["account_id"] == post.account_id
            && old["project_source_id"] == post.project_source_id
            && old["title"] == post.title
            && old["body_text"] == post.body_text
            && indices == current
            && old["scheduled_at"] == post.scheduled_at
            && old["access_mode"] == post.access_mode
            && old["subscription_level_id"].as_i64() == post.subscription_level_id
        {
            return Ok(true);
        }
        Err("existing Boosty part cannot be overwritten".into())
    }
    pub fn admit(&mut self, post: &PlannedPost) -> Result<()> {
        if self.external.iter().any(|r| {
            r["part_number"] == post.part_number
                || r["first_chapter_index"]
                    .as_i64()
                    .is_some_and(|a| a <= post.last_chapter_index)
                    && r["last_chapter_index"]
                        .as_i64()
                        .is_some_and(|b| b >= post.first_chapter_index)
        }) {
            return Err("part overlaps a linked external publication".into());
        }
        if post
            .chapters
            .iter()
            .any(|c| !self.indices.insert(c.chapter_index))
        {
            return Err("chapter already belongs to a planned part".into());
        }
        Ok(())
    }
}
