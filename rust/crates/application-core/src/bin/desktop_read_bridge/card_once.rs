//! Isolated, one-shot, query-only card reader. No write session or account loader.
use fuul_source_core::chapter_numbers::card_read_model::{rulate_numbering, source_titles};
use fuul_storage_core::project_store::desktop_read::card::{
    project_card_with_glossary, source_card,
};
use fuul_storage_core::project_store::desktop_read::{chapter_view, metrics, quality_view};
#[path = "account_report.rs"]
mod account_report;
#[path = "book_catalog.rs"]
mod book_catalog;
#[path = "linked_network.rs"]
mod linked_network;
use serde_json::Value;
use std::{
    ffi::OsString,
    path::{Path, PathBuf},
};

fn number(arg: Option<OsString>) -> Result<i64, Box<dyn std::error::Error>> {
    Ok(arg
        .ok_or("missing identity")?
        .to_str()
        .ok_or("invalid identity")?
        .parse()?)
}

pub(super) fn run(mode: &str) -> Result<(), Box<dyn std::error::Error>> {
    if mode == "--linked-network" {
        return linked_network::run();
    }
    if mode == "--book-catalog" {
        return book_catalog::run();
    }
    if mode == "--account-report" {
        return account_report::run();
    }
    if mode == "--card-chapter" {
        return chapter();
    }
    let mut args = std::env::args_os().skip(2);
    let db = PathBuf::from(args.next().ok_or("missing database")?);
    if !db.is_absolute() || !db.is_file() {
        return Err("existing absolute database required".into());
    }
    let account = number(args.next())?;
    let project = number(args.next())?;
    let source = args.next().map(|arg| number(Some(arg))).transpose()?;
    if args.next().is_some() {
        return Err("unexpected arguments".into());
    }
    let value = snapshot(mode, &db, account, project, source)?;
    println!("{}", serde_json::to_string(&value)?);
    Ok(())
}

fn snapshot(
    mode: &str,
    db: &Path,
    account: i64,
    project: i64,
    source: Option<i64>,
) -> Result<Value, Box<dyn std::error::Error>> {
    if mode != "--card-read" {
        if source.is_some() {
            return Err("unexpected source identity".into());
        }
        return match mode {
            "--card-metrics" => metrics::snapshot(db, account, project),
            "--card-quick-review" => quality_view::quick_review(db, account, project),
            "--card-term-consistency" => quality_view::term_consistency(db, account, project),
            _ => Err("unsupported card read mode".into()),
        };
    }
    let value = match source {
        Some(id) => {
            let mut value = source_card(db, account, project, id)?;
            let quality =
                source_titles(value["chapters"].as_array_mut().ok_or("missing chapters")?);
            value["quality"] = quality;
            value
        }
        None => {
            let mut value = project_card_with_glossary(db, account, project)?;
            let numbering =
                rulate_numbering(value["rulate"].as_array_mut().ok_or("missing Rulate TOC")?);
            value["numbering"] = numbering;
            value["quality_summary"] = quality_view::summary(db, account, project)?;
            value
        }
    };
    Ok(value)
}

fn chapter() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args_os().skip(2);
    let db = PathBuf::from(args.next().ok_or("missing database")?);
    if !db.is_absolute() || !db.is_file() {
        return Err("existing absolute database required".into());
    }
    let account = number(args.next())?;
    let project = number(args.next())?;
    let kind = args.next().ok_or("missing chapter kind")?;
    let id = number(args.next())?;
    let value = match kind.to_str() {
        Some("source") => {
            chapter_view::source_snapshot(&db, account, project, id, number(args.next())?)?
        }
        Some("translation") => {
            chapter_view::translation_snapshot(&db, account, project, id, number(args.next())?)?
        }
        Some("rulate") => chapter_view::rulate_snapshot(&db, account, project, id)?,
        _ => return Err("invalid chapter kind".into()),
    };
    if args.next().is_some() {
        return Err("unexpected arguments".into());
    }
    println!("{}", serde_json::to_string(&value)?);
    Ok(())
}
