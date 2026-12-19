//! Account-scoped daily statistics, durable upsert and monotone history state.
use super::scope::{self, SyncScope};
use crate::{project_store::ProjectStore, Result};
use rusqlite::{params, Connection, TransactionBehavior};
use std::collections::BTreeSet;

#[derive(Clone, Debug)]
pub struct DailyStat {
    pub date: String,
    /// Views, likes, thanks, bookmarks, purchases, subscriptions, audio.
    pub counts: [i64; 7],
    /// Income and author support; corrections can be negative.
    pub money: [f64; 2],
}

fn valid_date(s: &str) -> bool {
    if s.len() != 10 || s.as_bytes()[4] != b'-' || s.as_bytes()[7] != b'-' {
        return false;
    }
    let parts: Vec<_> = s.split('-').filter_map(|s| s.parse::<u32>().ok()).collect();
    let [year, month, day] = parts.as_slice() else {
        return false;
    };
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let last = match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if leap => 29,
        2 => 28,
        _ => return false,
    };
    *year >= 2000
        && *year <= 9999
        && *day > 0
        && *day <= last
        && s.bytes()
            .enumerate()
            .all(|(i, b)| i == 4 || i == 7 || b.is_ascii_digit())
}

fn validate(rows: &[DailyStat]) -> Result<()> {
    if rows.is_empty() || rows.len() > 20_000 {
        return Err("unconfirmed or oversized daily statistics".into());
    }
    let mut dates = BTreeSet::new();
    for row in rows {
        if !valid_date(&row.date)
            || !dates.insert(row.date.as_str())
            || row.counts.iter().any(|&v| v < 0)
            || row.money.iter().any(|v| !v.is_finite() || v.abs() > 1e15)
        {
            return Err("invalid or duplicate daily statistic".into());
        }
    }
    Ok(())
}

fn write(conn: &Connection, project: i64, full: bool, rows: &[DailyStat]) -> Result<()> {
    validate(rows)?;
    let mut statement = conn.prepare(
        "INSERT INTO rulate_daily_stats(project_id,stat_date,views,likes,thanks,bookmarks,
         income,author_support,purchases,subscriptions,audio)
         VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11)
         ON CONFLICT(project_id,stat_date) DO UPDATE SET views=excluded.views,
         likes=excluded.likes,thanks=excluded.thanks,bookmarks=excluded.bookmarks,
         income=excluded.income,author_support=excluded.author_support,
         purchases=excluded.purchases,subscriptions=excluded.subscriptions,
         audio=excluded.audio,synced_at=CURRENT_TIMESTAMP",
    )?;
    for row in rows {
        let c = row.counts;
        statement.execute(params![
            project,
            row.date,
            c[0],
            c[1],
            c[2],
            c[3],
            row.money[0],
            row.money[1],
            c[4],
            c[5],
            c[6]
        ])?;
    }
    conn.execute(
        "INSERT INTO rulate_stats_sync_state(project_id,full_history_synced,last_synced_at,last_error)
         VALUES(?1,?2,CURRENT_TIMESTAMP,'')
         ON CONFLICT(project_id) DO UPDATE SET
         full_history_synced=MAX(rulate_stats_sync_state.full_history_synced,excluded.full_history_synced),
         last_synced_at=CURRENT_TIMESTAMP,last_error='',updated_at=CURRENT_TIMESTAMP",
        params![project, i64::from(full)],
    )?;
    Ok(())
}

impl ProjectStore {
    pub fn rulate_statistics_needs_history(&self, scope: &SyncScope) -> Result<bool> {
        scope::current(&self.conn, scope)?;
        let complete: bool = self.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM rulate_stats_sync_state WHERE project_id=?1
             AND full_history_synced=1)",
            [scope.project],
            |r| r.get(0),
        )?;
        Ok(!complete)
    }

    pub fn save_rulate_statistics(
        &mut self,
        scope: &SyncScope,
        full: bool,
        rows: &[DailyStat],
    ) -> Result<usize> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        scope::current(&tx, scope)?;
        write(&tx, scope.project, full, rows)?;
        tx.commit()?;
        Ok(rows.len())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(date: &str, income: f64) -> DailyStat {
        DailyStat {
            date: date.into(),
            counts: [1, 2, 3, 4, 5, 6, 7],
            money: [income, 0.0],
        }
    }

    #[test]
    fn repeat_refresh_does_not_duplicate_or_delete_history() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE rulate_daily_stats(project_id INTEGER,stat_date TEXT,views INTEGER,
             likes INTEGER,thanks INTEGER,bookmarks INTEGER,income REAL,author_support REAL,
             purchases INTEGER,subscriptions INTEGER,audio INTEGER,synced_at TEXT,
             UNIQUE(project_id,stat_date));
             CREATE TABLE rulate_stats_sync_state(project_id INTEGER PRIMARY KEY,
             full_history_synced INTEGER,last_synced_at TEXT,last_error TEXT,updated_at TEXT);",
        )
        .unwrap();
        write(
            &conn,
            7,
            true,
            &[row("2024-02-29", 5.0), row("2026-12-01", 7.0)],
        )
        .unwrap();
        write(&conn, 7, false, &[row("2026-12-01", -2.0)]).unwrap();
        assert!(write(&conn, 7, false, &[row("2026-02-29", 99.0)]).is_err());
        assert!(write(
            &conn,
            7,
            false,
            &[row("2026-12-01", 0.0), row("2026-12-01", 1.0)]
        )
        .is_err());
        let (count, sum): (i64, f64) = conn
            .query_row(
                "SELECT COUNT(*),SUM(income) FROM rulate_daily_stats WHERE project_id=7",
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .unwrap();
        assert_eq!((count, sum), (2, 3.0));
        let full: i64 = conn
            .query_row(
                "SELECT full_history_synced FROM rulate_stats_sync_state WHERE project_id=7",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(full, 1);
    }
}
