//! Commit one confirmed replacement without altering remote settings or file-mode source data.
use super::{current, ReuploadItem, ReuploadPlan, ReuploadSelection};
use crate::{
    project_store::base::{changed, ProjectStore},
    Result,
};
use fuul_source_core::chapter_numbers::extract_chapter_number_smart;
use rusqlite::{params, TransactionBehavior};

impl ProjectStore {
    pub fn begin_reupload(&mut self, plan: &ReuploadPlan, item: &ReuploadItem) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        current(&tx, plan, item)?;
        changed(
            tx.execute(
                "UPDATE rulate_chapters SET last_error=?1 WHERE project_id=?2
             AND rulate_chapter_id=?3 AND last_error NOT LIKE 'RULATE_REUPLOAD_UNCERTAIN%'",
                params![item.intent(), plan.target.project, item.id()],
            )?,
            "previous replacement remains uncertain",
        )?;
        tx.commit()?;
        Ok(())
    }

    pub fn record_verified_reupload(
        &mut self,
        plan: &ReuploadPlan,
        item: &ReuploadItem,
    ) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        current(&tx, plan, item)?;
        let project = plan.target.project;
        let id = item.id();
        let number = extract_chapter_number_smart(item.title())?.filter(|n| *n > 0);
        changed(tx.execute(
            "UPDATE rulate_chapters SET chapter_title=?1,chapter_number=COALESCE(?2,chapter_number),
             chapter_html=?3,text_len=?4,sync_status='synced',last_error='',fetched_at=CURRENT_TIMESTAMP,
             updated_at=CURRENT_TIMESTAMP WHERE project_id=?5 AND rulate_chapter_id=?6",
            params![item.title(),number,item.html(),item.html().chars().count() as i64,project,id])?,
            "reupload local TOC entry disappeared")?;
        if matches!(&item.selection, ReuploadSelection::Linked { .. }) {
            for part in &item.parts {
                changed(
                    tx.execute(
                        "UPDATE source_chapters SET publish_status='published',publish_error='',
                    published_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
                    WHERE project_source_id=? AND chapter_index=?",
                        params![
                            part["project_source_id"]
                                .as_i64()
                                .ok_or("missing source ID")?,
                            part["chapter_index"]
                                .as_i64()
                                .ok_or("missing source index")?
                        ],
                    )?,
                    "linked source chapter disappeared",
                )?;
            }
        }
        tx.execute("UPDATE chapter_ads SET needs_regen=1,last_error=CASE WHEN last_error LIKE 'AD_WRITE_UNCERTAIN%' THEN last_error
            ELSE 'chapter was reuploaded; verify ad fragment' END,
            updated_at=CURRENT_TIMESTAMP WHERE owner_project_id=? AND rulate_chapter_id=?",params![project,id])?;
        super::super::commit::refresh(&tx, project)?;
        tx.commit()?;
        Ok(())
    }
}
