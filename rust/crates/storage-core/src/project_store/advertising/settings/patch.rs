//! Validate fields and calculate invalidation from actual before/after membership.
use crate::{project_store::base::one, Result};
use fuul_source_core::advertising::{flag, pool_reason, title};
use rusqlite::{params, Connection};
use serde_json::{json, Value};

pub(super) struct Delta {
    pub changed: bool,
    pub title: bool,
    pub membership: bool,
    pub excluded: bool,
}
fn normalized(before: &Value, change: &Value) -> Result<Value> {
    let fields = change.as_object().ok_or("invalid project patch")?;
    let mut after = before.clone();
    for (field, v) in fields {
        match field.as_str() {
            "id" => {}
            "ad_title" => after[field] = json!(v.as_str().ok_or("invalid ad title")?.trim()),
            "ads_is_new" | "ads_new_excluded" | "ads_excluded" => {
                if !v.is_boolean() && !matches!(v.as_i64(), Some(0 | 1)) {
                    return Err("invalid ad flag".into());
                }
                after[field] = json!(i64::from(flag(v)));
            }
            _ => return Err("unknown project advertising patch field".into()),
        }
    }
    Ok(after)
}
pub(super) fn apply(
    conn: &Connection,
    account: i64,
    id: i64,
    change: &Value,
    mode: &str,
    minimum: i64,
) -> Result<Delta> {
    let before = one(
        conn,
        "SELECT id,rulate_book_id,title_ru,ad_title,cover_url,ads_excluded,ads_is_new,
        ads_new_excluded FROM projects WHERE id=? AND account_id=?",
        params![id, account],
    )?;
    if before.is_null() {
        return Err("book is outside selected account".into());
    }
    let after = normalized(&before, change)?;
    let changed = before != after;
    if changed {
        conn.execute(
            "UPDATE projects SET ad_title=?,ads_is_new=?,ads_new_excluded=?,ads_excluded=?,
            updated_at=CURRENT_TIMESTAMP WHERE id=? AND account_id=?",
            params![
                after["ad_title"].as_str(),
                after["ads_is_new"].as_i64(),
                after["ads_new_excluded"].as_i64(),
                after["ads_excluded"].as_i64(),
                id,
                account
            ],
        )?;
    }
    Ok(Delta {
        changed,
        title: title(&before) != title(&after),
        membership: mode == "new"
            && pool_reason(&before, mode, minimum, false).is_empty()
                != pool_reason(&after, mode, minimum, false).is_empty(),
        excluded: !flag(&before["ads_excluded"]) && flag(&after["ads_excluded"]),
    })
}
pub(super) fn invalidate(
    conn: &Connection,
    account: i64,
    pool: bool,
    titles: &[i64],
    excluded: &[i64],
) -> Result<usize> {
    if pool {
        return Ok(conn.execute(
            "UPDATE chapter_ads SET needs_regen=1,updated_at=CURRENT_TIMESTAMP
            WHERE owner_project_id IN (SELECT id FROM projects WHERE account_id=?)",
            [account],
        )?);
    }
    let mut marked = 0;
    for id in titles.iter().chain(excluded) {
        marked+=conn.execute("UPDATE chapter_ads SET needs_regen=1,updated_at=CURRENT_TIMESTAMP
            WHERE needs_regen=0 AND id IN (SELECT chapter_ad_id FROM chapter_ad_projects WHERE advertised_project_id=?)",[id])?;
    }
    Ok(marked)
}
