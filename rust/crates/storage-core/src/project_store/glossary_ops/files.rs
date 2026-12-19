//! Original JSON mirror and generation map, atomically replaced one at a time.
use crate::{settings_io, Result};
use serde_json::{json, Value};
use std::{collections::BTreeSet, fs, path::Path};

const GLOSSARY: &str = "project_glossary.json";
const MAP: &str = "glossary_generation_map.json";

fn read(path: &Path) -> Result<Option<Value>> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() && !meta.file_type().is_symlink() => {
            Ok(Some(serde_json::from_slice(&fs::read(path)?)?))
        }
        Ok(_) => Err("glossary mirror is not a regular file".into()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

pub(super) fn glossary(folder: &Path) -> Result<Vec<Value>> {
    parse_glossary(read(&folder.join(GLOSSARY))?)
}

pub(super) fn parse_glossary(value: Option<Value>) -> Result<Vec<Value>> {
    match value {
        None => Ok(Vec::new()),
        Some(Value::Array(rows)) => Ok(rows),
        Some(Value::Object(rows)) => {
            let mut out = Vec::new();
            for (key, value) in rows {
                match value {
                    Value::Object(mut fields) => {
                        fields.entry("original").or_insert(json!(key));
                        out.push(Value::Object(fields));
                    }
                    Value::String(rus) => out.push(json!({"original":key,"rus":rus,"note":""})),
                    Value::Null => {}
                    _ => return Err("invalid legacy glossary row".into()),
                }
            }
            Ok(out)
        }
        _ => Err("invalid project glossary file".into()),
    }
}

pub(super) fn generation_map(folder: &Path) -> Result<BTreeSet<String>> {
    match read(&folder.join(MAP))? {
        None => Ok(BTreeSet::new()),
        Some(Value::Array(rows)) => rows
            .into_iter()
            .map(|row| {
                row.as_str()
                    .filter(|s| !s.is_empty())
                    .map(str::to_owned)
                    .ok_or_else(|| "invalid generation map path".into())
            })
            .collect(),
        _ => Err("invalid glossary generation map".into()),
    }
}

pub(super) fn write_glossary(folder: &Path, rows: &[Value]) -> Result<()> {
    settings_io::write(&folder.join(GLOSSARY), &json!(rows))?;
    Ok(())
}

pub(super) fn write_map(folder: &Path, paths: &BTreeSet<String>) -> Result<()> {
    settings_io::write(&folder.join(MAP), &json!(paths))?;
    Ok(())
}
