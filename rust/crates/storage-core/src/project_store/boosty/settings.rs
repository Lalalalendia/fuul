//! Legacy per-book defaults; never an exclusive publisher assignment.
use super::preview::PreviewRequest;
use crate::{
    project_store::base::{one, query, ProjectStore},
    Result,
};
use fuul_source_core::boosty::{normalize_schedule, PlanSettings, PlannedPost};
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::Value;

#[derive(Clone, Debug)]
pub struct BoostyProjectSettings {
    pub project_id: i64,
    pub account_id: i64,
    pub start_chapter_index: i64,
    pub first_part_number: i64,
    pub char_limit: i64,
    pub access_mode: String,
    pub subscription_level_id: Option<i64>,
    pub first_publish_at: String,
    pub interval_days: i64,
    pub enabled: bool,
}

fn require_target(conn: &Connection, project: i64, account: i64) -> Result<()> {
    if project <= 0 || one(conn, "SELECT id FROM projects WHERE id=?", [project])?.is_null() {
        return Err("unknown Boosty book".into());
    }
    if account <= 0 || one(conn, "SELECT id FROM boosty_accounts WHERE id=?", [account])?.is_null()
    {
        return Err("unknown Boosty account".into());
    }
    Ok(())
}

fn read(conn: &Connection, project: i64) -> Result<Value> {
    one(
        conn,
        "SELECT s.*,COALESCE(l.name,'') AS subscription_level_name,
            COALESCE(l.price_text,'') AS subscription_level_price
         FROM boosty_project_settings s LEFT JOIN boosty_subscription_levels l
            ON l.id=s.subscription_level_id WHERE s.project_id=?",
        [project],
    )
}

fn access_mode(value: &str) -> Result<&str> {
    match value {
        "" => Ok("subscribers"),
        "public" | "subscribers" | "subscribers_or_once" | "once" => Ok(value),
        _ => Err("unsupported Boosty access mode".into()),
    }
}

fn validate(input: &BoostyProjectSettings) -> Result<String> {
    if [
        input.project_id,
        input.account_id,
        input.start_chapter_index,
        input.first_part_number,
        input.char_limit,
        input.interval_days,
    ]
    .iter()
    .any(|n| *n <= 0)
    {
        return Err("invalid Boosty book settings".into());
    }
    access_mode(&input.access_mode)?;
    let schedule = normalize_schedule(&input.first_publish_at)?;
    if schedule.is_empty() {
        return Err("missing Boosty first publication date".into());
    }
    Ok(schedule)
}

fn validate_level(conn: &Connection, account: i64, level: Option<i64>) -> Result<()> {
    if let Some(id) = level {
        let row = one(
            conn,
            "SELECT account_id FROM boosty_subscription_levels WHERE id=?",
            [id],
        )?;
        if id <= 0 || row["account_id"] != account {
            return Err("foreign or missing Boosty subscription level".into());
        }
    }
    Ok(())
}

fn stored_request(
    row: &Value,
    end: Option<i64>,
    max_chapters: Option<usize>,
) -> Result<PreviewRequest> {
    let number = |key: &str| row[key].as_i64().ok_or("missing numeric Boosty setting");
    let text = |key: &str| row[key].as_str().ok_or("missing textual Boosty setting");
    Ok(PreviewRequest {
        settings: PlanSettings {
            project_id: number("project_id")?,
            account_id: number("account_id")?,
            project_source_id: 0,
            book_title: String::new(),
            first_part_number: number("first_part_number")?,
            first_publish_at: text("first_publish_at")?.to_owned(),
            interval_days: number("interval_days")?,
            access_mode: text("access_mode")?.to_owned(),
            subscription_level_id: row["subscription_level_id"].as_i64(),
            char_limit: usize::try_from(number("char_limit")?)?,
            max_chapters_per_part: max_chapters,
        },
        start: number("start_chapter_index")?,
        end,
    })
}

impl ProjectStore {
    pub fn require_boosty_book_account(&self, project: i64, account: i64) -> Result<()> {
        require_target(&self.conn, project, account)
    }

    /// The original "unassigned" list is the entire book catalogue.
    pub fn boosty_eligible_books(&self, account: i64) -> Result<Vec<Value>> {
        if one(
            &self.conn,
            "SELECT id FROM boosty_accounts WHERE id=?",
            [account],
        )?
        .is_null()
        {
            return Ok(Vec::new());
        }
        query(
            &self.conn,
            "SELECT id,title_ru,rulate_book_id,account_id FROM projects
             ORDER BY title_ru COLLATE NOCASE,id",
            [],
        )
    }

    pub fn boosty_project_settings(&self, project: i64) -> Result<Value> {
        read(&self.conn, project)
    }

    /// Legacy default selection may be incomplete until the user configures
    /// a date and level. Switching creators clears a foreign level only.
    pub fn assign_boosty_book_account(&mut self, project: i64, account: i64) -> Result<()> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        require_target(&tx, project, account)?;
        tx.execute(
            "INSERT INTO boosty_project_settings(project_id,account_id) VALUES(?,?)
             ON CONFLICT(project_id) DO UPDATE SET account_id=excluded.account_id,
             subscription_level_id=CASE WHEN subscription_level_id IN
                (SELECT id FROM boosty_subscription_levels WHERE account_id=excluded.account_id)
                THEN subscription_level_id ELSE NULL END,
             updated_at=CURRENT_TIMESTAMP",
            params![project, account],
        )?;
        tx.commit()?;
        Ok(())
    }

    /// Settings are preferences, not an instruction to submit a post.
    /// Keep a previously selected inactive level visible for operator repair;
    /// actual planning and submission revalidate active subscription levels.
    pub fn save_boosty_project_settings(&mut self, input: &BoostyProjectSettings) -> Result<Value> {
        let schedule = validate(input)?;
        let level = input.subscription_level_id.filter(|n| *n != 0);
        let mode = access_mode(&input.access_mode)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        require_target(&tx, input.project_id, input.account_id)?;
        validate_level(&tx, input.account_id, level)?;
        tx.execute(
            "INSERT INTO boosty_project_settings(project_id,account_id,start_chapter_index,
                first_part_number,char_limit,access_mode,subscription_level_id,first_publish_at,
                interval_days,enabled) VALUES(?,?,?,?,?,?,?,?,?,?)
             ON CONFLICT(project_id) DO UPDATE SET account_id=excluded.account_id,
                start_chapter_index=excluded.start_chapter_index,
                first_part_number=excluded.first_part_number,char_limit=excluded.char_limit,
                access_mode=excluded.access_mode,subscription_level_id=excluded.subscription_level_id,
                first_publish_at=excluded.first_publish_at,interval_days=excluded.interval_days,
                enabled=excluded.enabled,updated_at=CURRENT_TIMESTAMP",
            params![
                input.project_id,input.account_id,input.start_chapter_index,
                input.first_part_number,input.char_limit,mode,level,schedule,
                input.interval_days,i64::from(input.enabled)
            ],
        )?;
        let row = read(&tx, input.project_id)?;
        tx.commit()?;
        Ok(row)
    }

    /// Explicit read-only preview using the captured saved defaults. Optional
    /// end/max-chapters are per-operation, not new legacy schema columns.
    pub fn preview_saved_boosty(
        &self,
        project: i64,
        end: Option<i64>,
        max_chapters: Option<usize>,
    ) -> Result<Vec<PlannedPost>> {
        let row = self.boosty_project_settings(project)?;
        if row.is_null() {
            return Err("Boosty settings not configured".into());
        }
        self.preview_boosty(&stored_request(&row, end, max_chapters)?)
    }
}

#[cfg(test)]
mod tests;
