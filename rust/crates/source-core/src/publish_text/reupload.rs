//! Positional file-to-remote replacement. Chapter labels never select a remote ID.
use crate::{
    book_text::{trim, Result},
    ready_translation::text_to_html,
};
use serde_json::{json, Value};
use std::collections::HashSet;

fn field<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn position(value: &Value, count: usize) -> Result<usize> {
    let n = value
        .as_u64()
        .and_then(|n| usize::try_from(n).ok())
        .filter(|n| *n < count)
        .ok_or("invalid file chapter position")?;
    Ok(n)
}

pub fn pairs(targets: &[Value], files: &[Value], assignments: &Value) -> Result<Vec<Value>> {
    let defaults;
    let selected = if assignments.is_null() {
        defaults = (0..targets.len())
            .map(|n| {
                if n < files.len() {
                    json!(n)
                } else {
                    Value::Null
                }
            })
            .collect::<Vec<_>>();
        &defaults
    } else {
        assignments.as_array().ok_or("invalid file assignments")?
    };
    if selected.len() != targets.len() {
        return Err("assignment count differs from target count".into());
    }
    let mut ids = HashSet::new();
    let mut positions = HashSet::new();
    let mut out = Vec::new();
    for (target, selected) in targets.iter().zip(selected) {
        if selected.is_null() {
            continue;
        }
        let id = target["rulate_chapter_id"]
            .as_i64()
            .filter(|n| *n > 0)
            .ok_or("invalid remote chapter ID")?;
        let pos = position(selected, files.len())?;
        if !ids.insert(id) || !positions.insert(pos) {
            return Err("duplicate remote chapter or file position".into());
        }
        let source = &files[pos];
        let title = trim(field(source, "chapter_title"));
        let body = trim(field(source, "translated_text"));
        if title.is_empty() || body.is_empty() {
            return Err("empty file chapter title or text".into());
        }
        out.push(
            json!({"rulate_chapter_id":id,"old_title":field(target,"chapter_title"),
            "new_title":title,"chapter_html":text_to_html(body),"origin":field(source,"origin"),
            "file_position":pos+1}),
        );
    }
    if out.is_empty() {
        return Err("no mapped chapters".into());
    }
    Ok(out)
}

pub fn trailing_positions(count: usize, assignments: &[Value]) -> Vec<usize> {
    let last = assignments
        .iter()
        .filter_map(|v| position(v, count).ok())
        .max();
    last.map_or_else(Vec::new, |last| (last + 1..count).collect())
}

pub fn new_rows(
    files: &[Value],
    assignments: &[Value],
    selected: &[Value],
    options: &Value,
) -> Result<Vec<Value>> {
    let used = assignments
        .iter()
        .filter_map(Value::as_u64)
        .collect::<HashSet<_>>();
    let mut positions = Vec::new();
    for value in selected {
        let n = position(value, files.len())?;
        if used.contains(&(n as u64)) || positions.contains(&n) {
            return Err("file chapter is duplicated or already mapped".into());
        }
        positions.push(n);
    }
    positions.sort_unstable();
    let mut rows = Vec::new();
    for n in positions {
        let row = &files[n];
        let title = trim(field(row, "chapter_title"));
        let body = trim(field(row, "translated_text"));
        if title.is_empty() || body.is_empty() {
            return Err("empty new file chapter".into());
        }
        let option = &options[n.to_string()];
        let (paid, delayed) = if option.is_null() {
            (true, true)
        } else {
            let pair = option
                .as_array()
                .filter(|v| v.len() == 2)
                .ok_or("invalid file options")?;
            (
                pair[0].as_bool().ok_or("invalid paid option")?,
                pair[1].as_bool().ok_or("invalid delayed option")?,
            )
        };
        rows.push(json!({"file_position":n+1,"new_title":title,"translated_text":body,
            "chapter_html":text_to_html(body),"origin":field(row,"origin"),"is_paid":paid,"is_delayed":delayed}));
    }
    Ok(rows)
}
