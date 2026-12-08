//! Immutable provider atoms, render-domain contract and columnar-v1 payload.
use crate::{
    book_text::{trim, Result},
    chapter_context::{field, list, string},
};
use regex::Regex;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::OnceLock;
pub fn atoms(
    units: &[Value],
    job: &str,
    chapter: &str,
    ids: Option<&[Value]>,
) -> Result<Vec<Value>> {
    if ids.is_some_and(|ids| ids.len() != units.len()) {
        return Err("source_unit_ids must cover source_units 1:1".into());
    }
    units.iter().enumerate().map(|(i,u)|{
        let id=u.get("unit_id").ok_or("missing unit_id")?;
        Ok(json!({"job_id":job,"atom_id":string(id),"source_text":field(u,"source_text"),"order":i,"chapter_id":chapter,"render_domain_id":field(u,"render_domain_id"),"source_unit_id":ids.map(|v|v[i].clone()).unwrap_or_else(||u["source_unit_id"].clone())}))
    }).collect()
}
pub fn domain_rows(atoms: &[Value]) -> Vec<Value> {
    let mut out = Vec::new();
    let mut ids = Vec::new();
    let mut domain = String::new();
    for atom in atoms {
        let d = field(atom, "render_domain_id");
        if !ids.is_empty() && (d.is_empty() || d != domain) {
            out.push(json!([domain, std::mem::take(&mut ids)]));
        }
        if ids.is_empty() {
            domain = d;
        }
        ids.push(field(atom, "atom_id"));
    }
    if !ids.is_empty() {
        out.push(json!([domain, ids]));
    }
    out
}
fn group(out: &mut Vec<Value>, items: &[&Value]) {
    if items.is_empty() {
        return;
    }
    out.push(json!({"group_id":format!("g{:04}",out.len()),"job_id":field(items[0],"job_id"),"atom_ids":items.iter().map(|a|field(a,"atom_id")).collect::<Vec<_>>(),"source_text":items.iter().map(|a|field(a,"source_text")).collect::<Vec<_>>().join("\n")}));
}
pub fn groups(atoms: &[Value], max_atoms: i64, max_chars: i64) -> Vec<Value> {
    let mut out = Vec::new();
    let mut current: Vec<&Value> = Vec::new();
    let mut chars = 0i64;
    for atom in atoms {
        let n = field(atom, "source_text").chars().count() as i64;
        let d = field(atom, "render_domain_id");
        let changed = current
            .last()
            .is_some_and(|p| d.is_empty() || field(p, "render_domain_id") != d);
        if !current.is_empty()
            && (changed || current.len() as i64 >= max_atoms || chars + n > max_chars)
        {
            group(&mut out, &current);
            current.clear();
            chars = 0;
        }
        current.push(atom);
        chars += n;
    }
    group(&mut out, &current);
    out
}
pub fn serialize(atoms: &[Value], groups: &[Value], include_job: bool) -> Result<String> {
    let mut lookup = HashMap::new();
    for group in groups {
        let job = field(group, "job_id");
        let id = field(group, "group_id");
        let gid = if include_job {
            format!("{job}:{id}")
        } else {
            id
        };
        for id in list(&group["atom_ids"]) {
            lookup.insert((job.clone(), string(id)), gid.clone());
        }
    }
    let mut columns = vec![
        "atom_id",
        "semantic_group_id",
        "render_domain_id",
        "source_text",
    ];
    if include_job {
        columns.insert(0, "job_id");
    }
    let rows = atoms
        .iter()
        .map(|a| {
            let job = field(a, "job_id");
            let id = field(a, "atom_id");
            let group = lookup.get(&(job.clone(), id.clone()));
            let mut row = vec![
                json!(id),
                json!(group),
                json!(field(a, "render_domain_id")),
                json!(field(a, "source_text")),
            ];
            if include_job {
                row.insert(0, json!(job));
            }
            row
        })
        .collect::<Vec<_>>();
    // Exact original column order and compact JSON, not alphabetical object order.
    Ok(format!(
        "{{\"columns\":{},\"rows\":{}}}",
        serde_json::to_string(&columns)?,
        serde_json::to_string(&rows)?
    ))
}
fn source_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(||Regex::new(r"[0-9A-Za-zА-Яа-яЁё\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{f900}-\u{faff}\u{3040}-\u{30ff}\u{ac00}-\u{d7af}\u{20000}-\u{2fa1f}]").unwrap())
}
pub fn meaningful_target(text: &str) -> bool {
    source_re().is_match(text)
}
pub fn meaningful_unit(source: &str, target: &str) -> bool {
    static TARGET: OnceLock<Regex> = OnceLock::new();
    trim(source).is_empty()
        || (!(source_re().is_match(source)
            && !TARGET
                .get_or_init(|| Regex::new(r"[0-9A-Za-zА-Яа-яЁё]").unwrap())
                .is_match(target))
            && !trim(target).is_empty())
}
