//! Persist available old remote snapshots and immutable requested replacements before any write.
use super::{current, ReuploadPlan};
use crate::{project_store::base::ProjectStore, Result};
use serde_json::json;
use std::{fs::OpenOptions, io::Write, path::Path};

impl ProjectStore {
    pub fn backup_reupload(
        &self,
        plan: &ReuploadPlan,
        path: &Path,
        allow_missing: bool,
    ) -> Result<()> {
        let mut rows = Vec::new();
        for item in &plan.items {
            current(&self.conn, plan, item)?;
            if !allow_missing && !item.old_body_available() {
                return Err("old remote text unavailable; explicit confirmation required".into());
            }
            rows.push(json!({"rulate_chapter_id":item.id(),"rulate_book_id":plan.target.book,
                "chapter_url":item.remote["chapter_url"],"old_title":item.remote["chapter_title"],
                "old_html":item.remote["chapter_html"],"old_body_available":item.old_body_available(),
                "chapter_status":item.remote["chapter_status"],"is_paid":item.remote["is_paid"],
                "is_delayed":item.remote["is_delayed"],"scheduled_at":item.remote["scheduled_at"],
                "scheduled_text":item.remote["scheduled_text"],"new_title":item.title,"new_html":item.html}));
        }
        let record = json!({"schema":1,"project_id":plan.target.project,"account_id":plan.target.account,
            "note":"Only locally cached remote text is backed up; missing or stale remote text is not restorable from this file.",
            "chapters":rows});
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        // Never overwrite. A failed/incomplete write prevents browser mutation.
        let mut file = options.open(path)?;
        file.write_all(&serde_json::to_vec_pretty(&record)?)?;
        file.sync_all()?;
        Ok(())
    }
}
