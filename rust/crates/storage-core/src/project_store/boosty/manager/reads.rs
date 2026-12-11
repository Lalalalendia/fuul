//! Manager header reads deliberately exclude multi-megabyte chapter bodies.
use crate::{
    project_store::base::{query, ProjectStore},
    Result,
};
use rusqlite::params;
use serde_json::Value;

impl ProjectStore {
    pub fn boosty_post_headers(&self, project: i64, account: Option<i64>) -> Result<Vec<Value>> {
        query(&self.conn,"SELECT p.id,p.project_id,p.account_id,p.part_number,p.title,
            p.first_chapter_index,p.last_chapter_index,p.char_count,p.scheduled_at,p.access_mode,
            p.subscription_level_id,p.status,p.remote_url,p.last_error,p.confirmation_method,
            p.confirmed_at,COALESCE(l.name,'') AS subscription_level_name
            FROM boosty_posts p LEFT JOIN boosty_subscription_levels l ON l.id=p.subscription_level_id
            WHERE p.project_id=?1 AND (?2 IS NULL OR p.account_id=?2)
            ORDER BY p.part_number,p.id",params![project,account])
    }

    pub fn boosty_external_posts(&self, project: i64, account: Option<i64>) -> Result<Vec<Value>> {
        query(&self.conn,"SELECT * FROM boosty_external_posts WHERE project_id=?1
            AND (?2 IS NULL OR lower(creator_slug)=(SELECT lower(creator_slug) FROM boosty_accounts WHERE id=?2))
            ORDER BY part_number,id",params![project,account])
    }
}
