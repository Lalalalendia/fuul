//! Explicit local first-profile registration, separate from manual login.
use super::profile::owner_id;
use crate::browser_runtime::initialize_new_profile;
use fuul_storage_core::{project_store::ProjectStore, Result};
use std::path::{Path, PathBuf};

fn new_path(root: &Path, slug: &str) -> Result<PathBuf> {
    if slug.is_empty()
        || !slug
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        || !root.is_absolute()
        || !root.is_dir()
    {
        return Err(
            "valid Boosty creator and existing absolute approved profile root required".into(),
        );
    }
    let root = root.canonicalize()?;
    Ok(root.join(format!("boosty_{slug}")))
}

/// The legacy basename is retained. The approved root must already exist.
/// Register exactly one new account and its exclusive marker; no browser,
/// network, credentials or subscription updates. Login is a separate command.
/// Existing or ambiguous identities, paths and orphan folders are refused.
pub fn create_boosty_profile(store: &mut ProjectStore, root: &Path, creator: &str) -> Result<i64> {
    let slug = creator.trim().trim_matches('/');
    let path = new_path(root, slug)?;
    let path_text = path.to_str().ok_or("non-Unicode Boosty profile path")?;
    let row = store.register_new_boosty_account(slug, path_text, |account| {
        initialize_new_profile(&path, owner_id(account)?)?;
        Ok(())
    })?;
    row["id"]
        .as_i64()
        .ok_or_else(|| "missing registered Boosty account ID".into())
}

/// Rebind only the isolated workspace's existing account to a fresh native
/// profile. The previous profile directory is not opened, copied or removed.
pub fn replace_boosty_profile(
    store: &mut ProjectStore,
    root: &Path,
    account: i64,
    creator: &str,
    expected: &str,
) -> Result<()> {
    let path = new_path(root, creator)?;
    let path_text = path.to_str().ok_or("non-Unicode Boosty profile path")?;
    store.rebind_boosty_profile(account, creator, expected, path_text, || {
        initialize_new_profile(&path, owner_id(account)?)?;
        Ok(())
    })
}

#[cfg(test)]
mod tests;
