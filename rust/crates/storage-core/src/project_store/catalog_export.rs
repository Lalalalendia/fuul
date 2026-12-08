//! Atomic export, strict field allowlists and source identity recheck.
use super::{
    catalog_model::{field, num},
    catalog_portfolio::portfolio,
    catalog_read::details,
};
use crate::Result;
use fuul_source_core::file_identity::atomic_output;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    fs,
    io::{BufWriter, Write},
    path::Path,
};

fn project_fields(v: &Value, keys: &[&str]) -> Value {
    Value::Object(keys.iter().map(|k| ((*k).into(), v[*k].clone())).collect())
}
fn list_fields(v: &Value, keys: &[&str]) -> Value {
    json!(v
        .as_array()
        .map(|a| a
            .iter()
            .map(|row| project_fields(row, keys))
            .collect::<Vec<_>>())
        .unwrap_or_default())
}
pub fn export(
    root: &Path,
    target: &Path,
    external: Option<&Path>,
    keys: Option<&[String]>,
    created: &str,
) -> Result<usize> {
    let parent = target
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    if !target
        .extension()
        .and_then(|s| s.to_str())
        .is_some_and(|s| s.eq_ignore_ascii_case("json"))
        || !parent.is_dir()
    {
        return Err("Choose a .json file in an existing directory".into());
    }
    if external.is_some_and(|p| !p.is_file()) {
        return Err("The selected external China Manager database is unavailable".into());
    }
    let snap = portfolio(root, external)?;
    let books = snap["books"].as_array().ok_or("missing catalog rows")?;
    let found = books
        .iter()
        .map(|b| field(b, "key"))
        .collect::<BTreeSet<_>>();
    if keys.is_some_and(|k| k.iter().any(|v| !found.contains(v.as_str()))) {
        return Err("Catalog changed; refresh before exporting the selection".into());
    }
    let mut count = 0usize;
    atomic_output(target, |file| {
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            file.set_permissions(fs::Permissions::from_mode(0o600))?;
        }
        let mut out = BufWriter::new(file);
        write!(out,"{{\n  \"format\":\"full_cycle_book_catalog_v1\",\n  \"generated_at\":{},\n  \"books\":[\n",serde_json::to_string(created)?)?;
        for b in books {
            if keys.is_some_and(|k| !k.iter().any(|s| s == field(b, "key"))) {
                continue;
            }
            let catalog = field(b, "catalog");
            let bid = num(b, "china_book_id");
            let record = export_record(root, external, b, catalog, bid)?;
            if count != 0 {
                out.write_all(b",\n")?;
            }
            serde_json::to_writer(&mut out, &record)?;
            count += 1;
        }
        write!(out, "\n  ],\n  \"book_count\":{count}\n}}\n")?;
        out.flush()?;
        out.get_ref().sync_all()?;
        Ok(())
    })?;
    Ok(count)
}

fn export_record(
    root: &Path,
    external: Option<&Path>,
    b: &Value,
    catalog: &str,
    bid: i64,
) -> Result<Value> {
    let mut record = json!({"key":field(b,"key"),"project_id":num(b,"project_id"),"catalog":if catalog.is_empty(){Value::Null}else{json!(catalog)},"catalog_book_id":bid,
        "title":field(b,"title"),"funnel_stage":field(b,"funnel_stage"),"rulate_id":num(b,"rulate_id"),"rulate_status":field(b,"rulate_status"),
        "collected_chapters":num(b,"collected"),"translated_chapters":num(b,"translated"),"toc_count":num(b,"toc_count"),"source_url":field(b,"source_url"),"needs_review":b["needs_review"]});
    if !catalog.is_empty() && bid > 0 {
        let d = details(root, bid, catalog, external, i32::MAX as i64)?
            .ok_or("Catalog book changed during export")?;
        if field(&d, "created_at") != field(b, "catalog_created_at")
            || field(&d, "cn_title") != field(b, "catalog_cn_title")
        {
            return Err("Catalog book changed during export".into());
        }
        record["metadata"] = project_fields(
            &d,
            &[
                "cn_title",
                "ru_title",
                "en_title",
                "chapter_count",
                "rulate_url",
                "rulate_status",
                "notes",
                "created_at",
                "updated_at",
                "last_checked_at",
            ],
        );
        record["sources"] = list_fields(
            &d["sources"],
            &[
                "domain",
                "book_url",
                "external_book_id",
                "chapter_count",
                "is_primary",
                "last_scan_status",
            ],
        );
        record["toc"] = list_fields(
            &d["toc"],
            &[
                "chapter_index",
                "chapter_title",
                "chapter_url",
                "source_url",
            ],
        );
        record["tags"] = list_fields(
            &d["tags"],
            &["raw_value", "lang", "cn_value", "en_value", "ru_value"],
        );
    }
    Ok(record)
}
