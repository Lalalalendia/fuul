//! Immutable replacement plan for one existing Rulate book. Never allocates remote IDs.
mod backup;
mod commit;
mod projection;

use super::plan::PublicationTarget;
use crate::{
    project_store::base::{clean, one, ProjectStore},
    Result,
};
use rusqlite::{params, Connection};
use serde_json::Value;
use std::collections::HashSet;

#[derive(Clone, Debug)]
pub enum ReuploadSelection {
    Linked {
        remote_id: i64,
    },
    File {
        remote_id: i64,
        title: String,
        html: String,
    },
}

impl ReuploadSelection {
    fn id(&self) -> i64 {
        match self {
            Self::Linked { remote_id } | Self::File { remote_id, .. } => *remote_id,
        }
    }
}

#[derive(Clone, Debug)]
pub struct ReuploadItem {
    selection: ReuploadSelection,
    remote: Value,
    parts: Vec<Value>,
    title: String,
    html: String,
}

impl ReuploadItem {
    pub fn id(&self) -> i64 {
        self.selection.id()
    }
    pub fn title(&self) -> &str {
        &self.title
    }
    pub fn html(&self) -> &str {
        &self.html
    }
    pub fn old_html(&self) -> &str {
        self.remote["chapter_html"].as_str().unwrap_or("")
    }
    pub fn old_title(&self) -> &str {
        self.remote["chapter_title"].as_str().unwrap_or("")
    }
    pub(super) fn remote(&self) -> &Value {
        &self.remote
    }

    pub(super) fn intent(&self) -> String {
        projection::intent(&self.remote, &self.parts, &self.title, &self.html)
    }

    pub fn old_body_available(&self) -> bool {
        !clean(self.remote["chapter_html"].as_str().unwrap_or("")).is_empty()
    }
}

pub struct ReuploadPlan {
    target: PublicationTarget,
    items: Vec<ReuploadItem>,
}

impl ReuploadPlan {
    pub fn target(&self) -> &PublicationTarget {
        &self.target
    }
    pub fn items(&self) -> &[ReuploadItem] {
        &self.items
    }
}

fn target(conn: &Connection, project: i64, account: i64) -> Result<PublicationTarget> {
    let row = one(
        conn,
        "SELECT p.rulate_book_id,p.rulate_url,p.account_id,a.site_user_id
         FROM projects p JOIN rulate_accounts a ON a.id=p.account_id WHERE p.id=?",
        [project],
    )?;
    let book = row["rulate_book_id"].as_i64().unwrap_or(0);
    let site_user = row["site_user_id"].as_i64().unwrap_or(0);
    if project <= 0 || account <= 0 || book <= 0 || site_user <= 0 || row["account_id"] != account {
        return Err("invalid reupload project/account identity".into());
    }
    Ok(PublicationTarget {
        project,
        source: 0,
        account,
        site_user,
        book,
        book_url: format!("https://tl.rulate.ru/book/{book}"),
    })
}

fn prepare(
    conn: &Connection,
    scope: &PublicationTarget,
    selection: ReuploadSelection,
) -> Result<ReuploadItem> {
    let id = selection.id();
    let remote = one(
        conn,
        "SELECT * FROM rulate_chapters WHERE project_id=? AND rulate_chapter_id=?",
        params![scope.project, id],
    )?;
    let url = remote["chapter_url"].as_str().unwrap_or("");
    let expected = format!("{}/{id}", scope.book_url);
    if id <= 0
        || remote.is_null()
        || url
            .split(['?', '#'])
            .next()
            .unwrap_or("")
            .trim_end_matches('/')
            != expected
    {
        return Err("missing or cross-book reupload target".into());
    }
    let parts = projection::parts(conn, scope.project, id)?;
    if parts.iter().any(|row| {
        row["publish_status"] == "publishing"
            || row["translation_status"] == "translating"
            || row["publish_error"]
                .as_str()
                .is_some_and(|s| s.starts_with(super::plan::CREATE_UNCERTAIN))
    }) {
        return Err("resolve interrupted source operation before reupload".into());
    }
    let (title, html) = match &selection {
        ReuploadSelection::Linked { .. } => projection::linked(&parts)?,
        ReuploadSelection::File { title, html, .. } => {
            (clean(title).to_owned(), clean(html).to_owned())
        }
    };
    if title.is_empty() || html.is_empty() {
        return Err("empty replacement title or body".into());
    }
    Ok(ReuploadItem {
        selection,
        remote,
        parts,
        title,
        html,
    })
}

fn current(conn: &Connection, plan: &ReuploadPlan, item: &ReuploadItem) -> Result<()> {
    if target(conn, plan.target.project, plan.target.account)? != plan.target {
        return Err("reupload account/book changed".into());
    }
    let mut fresh = prepare(conn, &plan.target, item.selection.clone())?;
    if fresh.remote["last_error"] == item.intent() {
        fresh.remote["last_error"] = item.remote["last_error"].clone();
    }
    if fresh.remote != item.remote
        || fresh.parts != item.parts
        || fresh.title != item.title
        || fresh.html != item.html
    {
        return Err("reupload local revision or mapping changed".into());
    }
    Ok(())
}

impl ProjectStore {
    pub fn plan_reupload(
        &self,
        project: i64,
        account: i64,
        selection: &[ReuploadSelection],
    ) -> Result<ReuploadPlan> {
        if selection.is_empty() {
            return Err("no reupload targets".into());
        }
        let target = target(&self.conn, project, account)?;
        let mut seen = HashSet::new();
        let mut items = Vec::new();
        for row in selection {
            if !seen.insert(row.id()) {
                return Err("duplicate reupload target".into());
            }
            let item = prepare(&self.conn, &target, row.clone())?;
            if item.remote["last_error"]
                .as_str()
                .is_some_and(|s| s.starts_with("RULATE_REUPLOAD_UNCERTAIN"))
            {
                return Err("existing replacement requires reconciliation".into());
            }
            items.push(item);
        }
        Ok(ReuploadPlan { target, items })
    }

    pub fn check_reupload(&self, plan: &ReuploadPlan, item: &ReuploadItem) -> Result<()> {
        current(&self.conn, plan, item)
    }
}

#[cfg(test)]
mod tests;
