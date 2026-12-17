//! Actual fragment editor with a durable intent before any remote mutation.
//! Reconciliation only reads; it never appends or edits a retained fragment.
use super::{dom, editor, erolate_fragment as fragment};
use crate::rulate_publishing::browser::RulatePage;
use fuul_storage_core::{project_store::erolate::AdWrite, Result};
use serde_json::Value;

fn open(page: &mut impl RulatePage, write: &AdWrite<'_>) -> Result<()> {
    dom::open_scoped(
        page,
        write.url(),
        write.book(),
        write.chapter(),
        write.site_user(),
    )?;
    Ok(())
}

pub fn apply_erolate(page: &mut impl RulatePage, write: &mut AdWrite<'_>) -> Result<Value> {
    open(page, write)?;
    let before = dom::observe(page)?;
    let html = write.html().to_owned();
    let edit = fragment::plan(&before, &html, &write.prior_verified_hashes())?;
    if edit.action != "unchanged" {
        editor::ready(page)?;
    }
    // SQLite commit must succeed before the first add/edit control is clicked.
    write.begin(edit.action, edit.after)?;
    if edit.action != "unchanged" {
        editor::edit(page, &before, edit.target)?;
        editor::save(page, &html)?;
    }
    open(page, write)?;
    let after = dom::observe(page)?;
    let proof = fragment::confirmed(&after, &html)?;
    write.finish(&proof)
}

pub fn reconcile_erolate(page: &mut impl RulatePage, write: &mut AdWrite<'_>) -> Result<Value> {
    open(page, write)?;
    let after = dom::observe(page)?;
    let proof = fragment::confirmed(&after, write.html())?;
    write.finish(&proof)
}
