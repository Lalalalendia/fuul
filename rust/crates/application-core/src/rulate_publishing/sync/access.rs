use super::super::browser::{self as b, Command, Result, RulatePage};
use fuul_storage_core::project_store::publishing::sync::SyncScope;
use serde_json::Value;

pub(super) fn authorized(page: &mut impl RulatePage, scope: &SyncScope, url: &str) -> Result<()> {
    b::navigate(page, url, "domcontentloaded")?;
    if b::bare_url(&b::current_url(page)?) != url
        || b::call(
            page,
            Command::AccountId,
            "sync account identity unavailable",
        )?
        .as_i64()
            != Some(scope.site_user)
    {
        return Err("sync account or page identity mismatch");
    }
    Ok(())
}

pub(super) fn evaluate(
    page: &mut impl RulatePage,
    script: &'static str,
    argument: Value,
) -> Result<Value> {
    b::call(
        page,
        Command::Evaluate {
            script,
            argument,
            frame: None,
        },
        "sync page evaluation failed",
    )
}
