//! Explicitly scoped Rulate publication, maintenance and synchronization.
#[path = "rulate_administration/bulk_ads.rs"]
mod bulk_ads;
#[path = "rulate_administration/catalog.rs"]
mod catalog;
#[path = "rulate_administration/maintenance.rs"]
mod maintenance;
#[path = "rulate_publish.rs"]
mod publish;
#[path = "rulate_reupload.rs"]
mod reupload;
#[path = "rulate_administration/settings.rs"]
mod settings;
#[path = "rulate_sync.rs"]
mod sync;

use fuul_storage_core::Result;
use std::{ffi::OsString, path::Path};

pub(super) fn run(mode: &str, args: &[OsString]) -> Result<()> {
    match (mode, args) {
        ("--rulate-import-books", [root, owner, driver]) => {
            catalog::run(Path::new(root), owner, Path::new(driver))
        }
        ("--rulate-ad-settings", [root, owner]) => settings::run(Path::new(root), owner),
        ("--rulate-bulk-ads-review", [root, owner]) => bulk_ads::review(Path::new(root), owner),
        ("--rulate-bulk-ads", [root, owner, driver]) => {
            bulk_ads::run(Path::new(root), owner, Path::new(driver))
        }
        ("--rulate-ads-review", [root, owner, project]) => {
            maintenance::review(Path::new(root), owner, project)
        }
        ("--rulate-ads", [root, owner, project, driver]) => {
            maintenance::run(Path::new(root), owner, project, Path::new(driver))
        }
        ("--rulate-reupload-review", [root, owner, project]) => {
            reupload::review(Path::new(root), owner, project)
        }
        ("--rulate-reupload", [root, owner, project, driver]) => {
            reupload::run(Path::new(root), owner, project, Path::new(driver))
        }
        ("--rulate-publish", [root, owner, project, driver]) => {
            publish::run(Path::new(root), owner, project, Path::new(driver))
        }
        ("--rulate-sync-toc", [root, owner, project, driver]) => {
            sync::run(Path::new(root), owner, project, Path::new(driver))
        }
        _ => Err("invalid Rulate administration operation scope".into()),
    }
}
