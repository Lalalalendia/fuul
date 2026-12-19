//! Atomically bind a positively observed, supported original and its TOC.
use super::{insert_toc_rows, validate_toc};
use crate::{
    project_store::{publishing::sync::SyncScope, source_url_identity, ProjectStore},
    Result,
};
use regex::Regex;
use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use std::sync::OnceLock;

fn route(url: &str, domain: &str, external: &str) -> bool {
    if let Ok(book) = fuul_source_core::profile_reader::ProfileBook::parse(url) {
        return book.domain() == domain.strip_prefix("www.").unwrap_or(domain)
            && book.id() == external;
    }
    static BOOK: OnceLock<Regex> = OnceLock::new();
    BOOK.get_or_init(|| {
        Regex::new(r"^https://(?:www\.)?(?:(69shuba\.com|101kanshu\.com|101kks\.com|twkan\.com)/book/([0-9]{1,20})(?:\.html?|/index\.html|/)?|(twbook\.cc|timotxt\.com)/([0-9]{1,20})(?:/dir)?/?|(greatlyname\.com)/shu/([0-9]{1,20})\.html/?|(qidiy\.com)/book/([0-9]{1,20})/?|(ixdzs\.tw|ixdzs8\.com)/read/([0-9]{1,20})/?|(quanben-xiaoshuo\.com)/n/([A-Za-z0-9_-]{1,128})(?:/xiaoshuo\.html)?/?|(nana00\.com)/(xs[0-9]{1,20})/?|(ttks\.tw)/novel/chapters/([A-Za-z0-9_-]{1,128})(?:/index\.html)?/?|(ffxs8\.com)/trxs/([0-9]{1,20})\.html/?|(fictionzone\.net)/novel/([a-z0-9-]{1,128})/?|((?:m\.)?xqishuta\.net)/Shtml([0-9]{1,20})\.html/?)$").unwrap()
    })
    .captures(url)
    .is_some_and(|c| {
        [1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 21].into_iter().find_map(|i| c.get(i)).map(|m| m.as_str()) == Some(domain)
            && [2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22].into_iter().find_map(|i| c.get(i)).map(|m| m.as_str()) == Some(external)
    })
}

fn check_discovery(conn: &Connection, scope: &SyncScope, url: &str, domain: &str) -> Result<()> {
    let confirmed: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM rulate_source_discovery d
         JOIN projects p ON p.id=d.project_id AND p.account_id=d.account_id
         JOIN rulate_accounts a ON a.id=p.account_id
         WHERE p.id=?1 AND p.account_id=?2 AND p.rulate_book_id=?3
         AND a.site_user_id=?4 AND d.rulate_book_id=?3 AND d.scan_status='found'
         AND d.source_url=?5 AND d.source_domain IN (?6,?7))",
        params![
            scope.project,
            scope.account,
            scope.book,
            scope.site_user,
            url,
            domain,
            format!("www.{domain}")
        ],
        |r| r.get(0),
    )?;
    if !confirmed {
        return Err("discovered source or account binding changed".into());
    }
    Ok(())
}

fn ensure_new(
    conn: &Connection,
    project: i64,
    url: &str,
    domain: &str,
    external: &str,
) -> Result<()> {
    let identity = source_url_identity(url)?;
    let mut statement = conn.prepare(
        "SELECT source_url,domain,external_book_id FROM project_sources WHERE project_id=?1",
    )?;
    let mut rows = statement.query([project])?;
    while let Some(row) = rows.next()? {
        let known_url: String = row.get(0)?;
        let known_domain: String = row.get(1)?;
        let known_id: String = row.get(2)?;
        if source_url_identity(&known_url)? == identity
            || (known_domain.trim_start_matches("www.") == domain && known_id == external)
            || route(&known_url, domain, external)
        {
            return Err("original already bound; preserve existing source".into());
        }
    }
    Ok(())
}

impl ProjectStore {
    pub fn save_discovered_public_toc(
        &mut self,
        scope: &SyncScope,
        url: &str,
        identity: (&str, &str),
        toc: &[Value],
    ) -> Result<Value> {
        let (domain, external) = identity;
        if !route(url, domain, external) {
            return Err("unsupported discovered book URL".into());
        }
        let existing = validate_toc(&json!({"source":{"toc_count":0},"existing":[]}), toc)?;
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        check_discovery(&tx, scope, url, domain)?;
        ensure_new(&tx, scope.project, url, domain, external)?;
        tx.execute(
            "INSERT INTO project_sources(project_id,source_book_id,source_url,domain,
             external_book_id,toc_count,is_primary,auto_check) VALUES(?1,0,?2,?3,?4,0,
             NOT EXISTS(SELECT 1 FROM project_sources WHERE project_id=?1),0)",
            params![scope.project, url, domain, external],
        )?;
        let source = tx.last_insert_rowid();
        let added = insert_toc_rows(&tx, source, toc, &existing)?;
        tx.commit()?;
        Ok(json!({"source":source,"added":added,"toc_count":toc.len()}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_route_and_aliases() {
        assert!(route(
            "https://www.101kks.com/book/42.html",
            "101kks.com",
            "42"
        ));
        assert!(!route(
            "https://101kks.com.evil.test/book/42",
            "101kks.com",
            "42"
        ));
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE project_sources(project_id INTEGER,source_url TEXT,domain TEXT,external_book_id TEXT);
             INSERT INTO project_sources VALUES(1,'https://101kks.com/book/42/','101kks.com','42');",
        )
        .unwrap();
        assert!(ensure_new(
            &conn,
            1,
            "https://www.101kks.com/book/42.html",
            "101kks.com",
            "42"
        )
        .is_err());
        assert!(ensure_new(
            &conn,
            2,
            "https://www.101kks.com/book/42.html",
            "101kks.com",
            "42"
        )
        .is_ok());
    }
}
