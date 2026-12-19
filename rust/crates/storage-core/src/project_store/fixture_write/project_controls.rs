//! Scoped local project-card writes. No source collection or remote publication.
use super::session::FixtureWriteSession;
use crate::Result;
use regex::Regex;
use rusqlite::{params, Connection, TransactionBehavior};
use std::{collections::BTreeSet, sync::OnceLock};

const MAX_SELECTION: usize = 512;
const MAX_PAIRS: usize = 4096;

fn known_state(value: &str) -> bool {
    matches!(value, "active" | "completed" | "archive")
}

fn selection(ids: &[i64]) -> Result<BTreeSet<i64>> {
    if ids.is_empty() || ids.len() > MAX_SELECTION || ids.iter().any(|id| *id <= 0) {
        return Err("invalid or oversized chapter selection".into());
    }
    Ok(ids.iter().copied().collect())
}

fn source_scope(conn: &Connection, account: i64, project: i64, source: i64) -> Result<()> {
    if account < 0 || project <= 0 || source <= 0 {
        return Err("invalid chapter link scope".into());
    }
    let valid: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM project_sources s JOIN projects p ON p.id=s.project_id
          WHERE s.id=?1 AND p.id=?2 AND p.account_id=?3)",
        params![source, project, account],
        |row| row.get(0),
    )?;
    if !valid {
        return Err("source is outside selected project and account".into());
    }
    Ok(())
}

fn validate_remote(conn: &Connection, project: i64, ids: &BTreeSet<i64>) -> Result<()> {
    for id in ids {
        let exists: bool = conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM rulate_chapters
              WHERE project_id=?1 AND rulate_chapter_id=?2)",
            params![project, id],
            |row| row.get(0),
        )?;
        if !exists {
            return Err("selected Rulate chapter no longer exists in project snapshot".into());
        }
    }
    Ok(())
}

fn validate_local(conn: &Connection, source: i64, indexes: &BTreeSet<i64>) -> Result<()> {
    // The native TOC currently exposes only locally persisted chapter rows.
    for index in indexes {
        let exists: bool = conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM source_chapters
              WHERE project_source_id=?1 AND chapter_index=?2)",
            params![source, index],
            |row| row.get(0),
        )?;
        if !exists {
            return Err("selected source chapter no longer exists in local snapshot".into());
        }
    }
    Ok(())
}

fn add_links(
    conn: &Connection,
    project: i64,
    source: i64,
    local: &BTreeSet<i64>,
    remote: &BTreeSet<i64>,
) -> Result<()> {
    if local.len().saturating_mul(remote.len()) > MAX_PAIRS {
        return Err("manual chapter link pair budget exceeded".into());
    }
    validate_local(conn, source, local)?;
    let mut statement = conn.prepare(
        "INSERT OR IGNORE INTO source_rulate_links
          (project_id,project_source_id,source_chapter_index,rulate_chapter_id)
          VALUES(?1,?2,?3,?4)",
    )?;
    for index in local {
        for id in remote {
            statement.execute(params![project, source, index, id])?;
        }
    }
    Ok(())
}

fn remove_links(
    conn: &Connection,
    project: i64,
    source: i64,
    remote: &BTreeSet<i64>,
) -> Result<()> {
    let mut statement = conn.prepare(
        "DELETE FROM source_rulate_links
          WHERE project_id=?1 AND project_source_id=?2 AND rulate_chapter_id=?3",
    )?;
    for id in remote {
        statement.execute(params![project, source, id])?;
    }
    Ok(())
}

fn public_source_binding(url: &str) -> Result<(String, String)> {
    if let Ok(book) = fuul_source_core::profile_reader::ProfileBook::parse(url) {
        return Ok((book.domain().to_owned(), book.id().to_owned()));
    }
    static BOOK: OnceLock<Regex> = OnceLock::new();
    let captures = BOOK
        .get_or_init(|| {
            Regex::new(r"^https://(?:www\.)?(?:(69shuba\.com|101kanshu\.com|101kks\.com|twkan\.com)/book/([0-9]{1,20})(?:\.html?|/index\.html|/)?|(twbook\.cc|timotxt\.com)/([0-9]{1,20})(?:/dir)?/?|(greatlyname\.com)/shu/([0-9]{1,20})\.html/?|(qidiy\.com)/book/([0-9]{1,20})/?|(ixdzs\.tw|ixdzs8\.com)/read/([0-9]{1,20})/?|(quanben-xiaoshuo\.com)/n/([A-Za-z0-9_-]{1,128})(?:/xiaoshuo\.html)?/?|(nana00\.com)/(xs[0-9]{1,20})/?|(ttks\.tw)/novel/chapters/([A-Za-z0-9_-]{1,128})(?:/index\.html)?/?|(ffxs8\.com)/trxs/([0-9]{1,20})\.html/?|(fictionzone\.net)/novel/([a-z0-9-]{1,128})/?|((?:m\.)?xqishuta\.net)/Shtml([0-9]{1,20})\.html/?)$").unwrap()
        })
        .captures(url)
        .ok_or("unsupported public book URL")?;
    let domain = [1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 21]
        .into_iter()
        .find_map(|i| captures.get(i))
        .ok_or("missing source domain")?
        .as_str();
    let external = [2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22]
        .into_iter()
        .find_map(|i| captures.get(i))
        .ok_or("missing source book")?
        .as_str();
    Ok((domain.to_owned(), external.to_owned()))
}

fn insert_public_source(conn: &Connection, account: i64, project: i64, raw: &str) -> Result<()> {
    let url = raw.trim();
    let (domain, external) = public_source_binding(url)?;
    let valid: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM projects WHERE id=?1 AND account_id=?2)",
        params![project, account],
        |row| row.get(0),
    )?;
    if account <= 0 || project <= 0 || !valid {
        return Err("project outside account".into());
    }
    let exists: bool = conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM project_sources WHERE project_id=?1 AND
         (source_url=?2 OR (domain IN (?3,?4) AND external_book_id=?5)))",
        params![project, url, domain, format!("www.{domain}"), external],
        |row| row.get(0),
    )?;
    if exists {
        return Err("source already bound".into());
    }
    // A public URL is not a local catalog book. Never invent a catalog ID,
    // reset an existing primary source or silently enable background checks.
    conn.execute(
        "INSERT INTO project_sources(project_id,source_book_id,source_url,domain,external_book_id,
         toc_count,is_primary,auto_check) VALUES(?1,0,?2,?3,?4,0,
         NOT EXISTS(SELECT 1 FROM project_sources WHERE project_id=?1),0)",
        params![project, url, domain, external],
    )?;
    Ok(())
}

impl FixtureWriteSession {
    pub fn add_public_source(&mut self, account: i64, project: i64, url: &str) -> Result<()> {
        if !self.writes_available() {
            return Err("profile recovery required".into());
        }
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        insert_public_source(&tx, account, project, url)?;
        tx.commit()?;
        Ok(())
    }

    /// Compare the loaded lifecycle under the same immediate transaction.
    /// Preserve the original separate technical pipeline state.
    pub fn set_project_lifecycle(
        &mut self,
        account: i64,
        project: i64,
        expected: &str,
        state: &str,
    ) -> Result<()> {
        if account < 0 || project <= 0 || !known_state(expected) || !known_state(state) {
            return Err("invalid lifecycle transition".into());
        }
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let changed = tx.execute(
            "UPDATE projects SET lifecycle_status=?1,updated_at=CURRENT_TIMESTAMP
              WHERE id=?2 AND account_id=?3 AND lifecycle_status=?4",
            params![state, project, account, expected],
        )?;
        if changed != 1 {
            return Err("project lifecycle changed or project outside account".into());
        }
        tx.commit()?;
        Ok(())
    }

    /// Explicit N:M anchors on selected stored identities only. None removes
    /// selected Rulate anchors within the current source, not publication state.
    pub fn edit_chapter_links(
        &mut self,
        account: i64,
        project: i64,
        source: i64,
        local: Option<&[i64]>,
        remote: &[i64],
    ) -> Result<()> {
        let remote = selection(remote)?;
        let local = local.map(selection).transpose()?;
        let tx = self
            .store
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        source_scope(&tx, account, project, source)?;
        validate_remote(&tx, project, &remote)?;
        match local {
            Some(local) => add_links(&tx, project, source, &local, &remote)?,
            None => remove_links(&tx, project, source, &remote)?,
        }
        tx.commit()?;
        Ok(())
    }
}

#[cfg(test)]
mod public_source_tests {
    use super::*;

    #[test]
    fn add_source_checks_scope_and_never_replaces_existing_binding() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE projects(id INTEGER PRIMARY KEY,account_id INTEGER);
             CREATE TABLE project_sources(project_id INTEGER,source_book_id INTEGER,
             source_url TEXT,domain TEXT,external_book_id TEXT,toc_count INTEGER,
             is_primary INTEGER,auto_check INTEGER);
             INSERT INTO projects VALUES(1,7);",
        )
        .unwrap();
        let first = "https://101kks.com/book/123.html";
        assert!(insert_public_source(&conn, 8, 1, first).is_err());
        assert!(insert_public_source(&conn, 7, 1, "https://example.test/book/123").is_err());
        insert_public_source(&conn, 7, 1, first).unwrap();
        assert!(insert_public_source(&conn, 7, 1, first).is_err());
        assert!(insert_public_source(&conn, 7, 1, "https://www.101kks.com/book/123/").is_err());
        insert_public_source(&conn, 7, 1, "https://69shuba.com/book/456.htm").unwrap();
        insert_public_source(&conn, 7, 1, "https://twkan.com/book/987.html").unwrap();
        insert_public_source(&conn, 7, 1, "https://www.twbook.cc/555/").unwrap();
        assert!(insert_public_source(&conn, 7, 1, "https://twbook.cc/555/dir").is_err());
        assert!(insert_public_source(&conn, 7, 1, "https://twbook.cc/555/12.html").is_err());
        insert_public_source(&conn, 7, 1, "https://greatlyname.com/shu/99.html").unwrap();
        insert_public_source(&conn, 7, 1, "https://www.qidiy.com/book/101/").unwrap();
        assert!(insert_public_source(&conn, 7, 1, "https://qidiy.com/book/101_2/").is_err());
        insert_public_source(&conn, 7, 1, "https://ixdzs.tw/read/101/").unwrap();
        insert_public_source(&conn, 7, 1, "https://ixdzs8.com/read/101/").unwrap();
        assert!(insert_public_source(&conn, 7, 1, "https://www.ixdzs8.com/read/101").is_err());
        assert!(insert_public_source(&conn, 7, 1, "https://ixdzs.tw/read/101/p2.html").is_err());
        insert_public_source(&conn, 7, 1, "https://www.timotxt.com/42/dir").unwrap();
        insert_public_source(&conn, 7, 1, "https://quanben-xiaoshuo.com/n/a-book/").unwrap();
        assert!(
            insert_public_source(&conn, 7, 1, "https://quanben-xiaoshuo.com/n/a-book/1.html")
                .is_err()
        );
        assert!(insert_public_source(&conn, 7, 1, "https://timotxt.com/42/").is_err());
        insert_public_source(&conn, 7, 1, "https://nana00.com/xs42/").unwrap();
        insert_public_source(&conn, 7, 1, "https://ttks.tw/novel/chapters/a-book/").unwrap();
        assert!(insert_public_source(&conn, 7, 1, "https://nana00.com/xs42/7.html").is_err());
        assert!(insert_public_source(
            &conn,
            7,
            1,
            "https://ttks.tw/novel/chapters/a-book/index.html"
        )
        .is_err());
        insert_public_source(&conn, 7, 1, "https://www.ffxs8.com/trxs/42.html").unwrap();
        assert!(insert_public_source(&conn, 7, 1, "https://ffxs8.com/trxs/42/1.html").is_err());
        insert_public_source(&conn, 7, 1, "https://fictionzone.net/novel/test-book").unwrap();
        assert!(
            insert_public_source(&conn, 7, 1, "https://fictionzone.net/novel/test-book/7").is_err()
        );
        insert_public_source(&conn, 7, 1, "https://m.xqishuta.net/Shtml42.html").unwrap();
        assert!(
            insert_public_source(&conn, 7, 1, "https://m.xqishuta.net/Shtml42_2.html").is_err()
        );
        for url in [
            "https://biquge.tw/book/42.html",
            "https://www.pinellianovel.com/books/test-book.html",
            "https://seyuwen.com/book/test-book/",
            "https://www.westnovel.com/dd/test-book/",
            "https://xxbiqu.com/book/test-book/",
            "https://wtr-lab.com/en/novel/42",
            "https://m.u9mm.com/novel/test-book.html",
            "https://m.po18cg.com/novel/test-book.html",
            "https://quanben5.com/n/test-book/",
            "https://shubaowb.com/novel/42/dir/1.html",
            "https://www.sudugu.org/42/",
            "https://www.banxianovel.com/book/42.html",
            "https://www.banxiatw.com/banxia/42.html",
        ] {
            insert_public_source(&conn, 7, 1, url).unwrap();
        }
        assert!(insert_public_source(&conn, 7, 1, "https://biquge.tw/book/42/7.html").is_err());
        assert!(insert_public_source(&conn, 7, 1, "https://5scw.com/book/42/").is_err());
        let counts: (i64, i64, i64, i64) = conn
            .query_row(
                "SELECT COUNT(*),SUM(is_primary),SUM(auto_check),SUM(source_book_id) FROM project_sources",
                [],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )
            .unwrap();
        assert!(
            insert_public_source(&conn, 7, 1, "https://shubaowb.com/novel/42/dir/2.html").is_err()
        );
        assert_eq!(counts, (28, 1, 0, 0));
    }
}
