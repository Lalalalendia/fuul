//! Individual monitor opt-in on the existing project source row.
use super::{catalog, review::binding_row};
use crate::{
    monitor_journal,
    project_store::{base::ProjectStore, workspace_exchange::Scope},
    Result,
};
use rusqlite::{params, Connection, TransactionBehavior};
use std::path::Path;

fn validate_enable(conn: &Connection, root: &Path, scope: Scope, expected: bool) -> Result<()> {
    let source = binding_row(conn, scope, expected)?;
    if !matches!(
        source["domain"].as_str(),
        Some(
            "69shuba.com"
                | "www.69shuba.com"
                | "101kanshu.com"
                | "www.101kanshu.com"
                | "101kks.com"
                | "www.101kks.com"
        )
    ) || !source["source_url"]
        .as_str()
        .is_some_and(|url| url.starts_with("https://"))
    {
        return Err("unsupported public monitor layout".into());
    }
    let catalog_conn = catalog::open(root, false)?;
    let tx = catalog_conn.unchecked_transaction()?;
    let catalog = catalog::snapshot(&tx, &source)?;
    if source["toc_count"].as_u64() != catalog["toc"].as_array().map(|rows| rows.len() as u64) {
        return Err("local monitor catalog must be complete".into());
    }
    tx.commit()?;
    Ok(())
}

pub(in crate::project_store) fn set_monitor_flag(
    store: &mut ProjectStore,
    root: &Path,
    scope: Scope,
    expected: bool,
    enabled: bool,
) -> Result<()> {
    monitor_journal::require_clear(root)?;
    if scope.account <= 0 || scope.project <= 0 || scope.source <= 0 || expected == enabled {
        return Err("invalid monitor flag transition".into());
    }
    let tx = store
        .conn
        .transaction_with_behavior(TransactionBehavior::Immediate)?;
    if enabled {
        validate_enable(&tx, root, scope, expected)?;
    }
    if tx.execute(
        "UPDATE project_sources SET auto_check=?1,
         next_check_at=CASE WHEN ?1=1 THEN '' ELSE next_check_at END,
         updated_at=CURRENT_TIMESTAMP
         WHERE id=?2 AND project_id=?3 AND auto_check=?4
         AND EXISTS (SELECT 1 FROM projects p WHERE p.id=?3 AND p.account_id=?5)",
        params![
            i64::from(enabled),
            scope.source,
            scope.project,
            i64::from(expected),
            scope.account
        ],
    )? != 1
    {
        return Err("monitor flag changed or source outside selected account/project".into());
    }
    tx.commit()?;
    Ok(())
}
