//! Common v1 chapter exchange identity, validation and archive helpers.
use crate::book_text::{trim, Result};
use regex::Regex;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{collections::HashSet, fs::File, io::Write, sync::OnceLock};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

pub const DOCX_FORMAT: &str = "full_cycle_app.chapter_exchange.docx";
pub const ZIP_FORMAT: &str = "full_cycle_app.chapter_exchange";
pub(crate) fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
pub(crate) fn num(v: &Value, k: &str) -> i64 {
    v[k].as_i64().unwrap_or(0)
}
pub(crate) fn flag(v: &Value, k: &str) -> bool {
    v[k].as_bool().unwrap_or(false)
}
pub(crate) fn fallback<'a>(s: &'a str, d: &'a str) -> &'a str {
    if s.is_empty() {
        d
    } else {
        s
    }
}
pub(crate) fn domain(v: &Value) -> &str {
    fallback(field(v, "domain"), field(v, "source_domain"))
}
pub(crate) fn sha(s: &str) -> String {
    format!("{:x}", Sha256::digest(s.as_bytes()))
}
pub fn source_hash(source: &Value) -> String {
    let d = trim(domain(source)).to_lowercase();
    sha(&format!(
        "{}\n{}",
        d.strip_prefix("www.").unwrap_or(&d),
        trim(field(source, "external_book_id"))
    ))[..20]
        .to_owned()
}
pub fn document_matches(info: &Value, source: &Value) -> bool {
    let expected = trim(field(info, "source_identity_hash")).to_lowercase();
    expected.is_empty() || expected == source_hash(source)
}
pub(crate) fn domain_key(v: &Value) -> String {
    let s = domain(v).to_lowercase();
    s.strip_prefix("www.").unwrap_or(&s).to_owned()
}
pub fn archive_matches(manifest: &Value, source: &Value) -> bool {
    let a = &manifest["source"];
    let (a_d, b_d) = (domain_key(a), domain_key(source));
    let (a_e, b_e) = (
        field(a, "external_book_id"),
        field(source, "external_book_id"),
    );
    (a_d.is_empty() || b_d.is_empty() || a_d == b_d)
        && (a_e.is_empty() || b_e.is_empty() || a_e == b_e)
}
pub fn suggested_name(project: &str, domain: &str, kind: &str, docx: bool) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r#"[<>:"/\\|?*\x00-\x1f]+"#).unwrap());
    let safe = |s: &str, d: &str| {
        let v = re.replace_all(s, "_");
        let v = v
            .trim_matches([' ', '.', '_'])
            .chars()
            .take(120)
            .collect::<String>();
        if v.is_empty() {
            d.to_owned()
        } else {
            v
        }
    };
    format!(
        "{} - {} - {}.{}",
        safe(project, "project"),
        safe(domain, "source"),
        if kind == "source" {
            "исходники"
        } else {
            "переводы"
        },
        if docx { "docx" } else { "zip" }
    )
}
pub(crate) fn validate_kind(kind: &str) -> Result<()> {
    if matches!(kind, "source" | "translation") {
        Ok(())
    } else {
        Err("unknown chapter exchange kind".into())
    }
}
pub(crate) fn validate_index(index: i64, seen: &mut HashSet<i64>) -> Result<()> {
    if index <= 0 || !seen.insert(index) {
        Err("Некорректная или повторяющаяся метка главы".into())
    } else {
        Ok(())
    }
}
pub(crate) fn chosen_rows<'a>(rows: &'a [Value], kind: &str, docx: bool) -> Result<Vec<&'a Value>> {
    validate_kind(kind)?;
    let mut selected = Vec::new();
    let mut seen = HashSet::new();
    for row in rows {
        let keys: &[&str] = if kind == "translation" {
            &["translated_text"]
        } else if docx {
            &[
                "source_text",
                "normalized_source_text",
                "edited_source_text",
            ]
        } else {
            &["source_text", "edited_source_text"]
        };
        if keys.iter().all(|k| trim(field(row, k)).is_empty()) {
            continue;
        }
        let index = num(row, "chapter_index");
        validate_index(index, &mut seen)?;
        if docx && index > 999999 {
            return Err("DOCX v1 chapter bookmark exceeds six digits".into());
        }
        selected.push(row);
    }
    if selected.is_empty() {
        return Err("Нет глав для экспорта".into());
    }
    Ok(selected)
}
pub(crate) fn working(row: &Value) -> (&str, bool, bool) {
    let original = field(row, "source_text");
    let normalized = field(row, "normalized_source_text");
    let edited = field(row, "edited_source_text");
    let had_edited = !trim(field(row, "edited_at")).is_empty();
    let had_normalized = !trim(normalized).is_empty();
    (
        if had_edited {
            edited
        } else if had_normalized {
            normalized
        } else {
            original
        },
        had_edited,
        had_normalized,
    )
}
pub(crate) fn put(z: &mut ZipWriter<File>, name: &str, data: &[u8]) -> Result<()> {
    z.start_file(
        name,
        SimpleFileOptions::default().compression_method(CompressionMethod::Deflated),
    )?;
    z.write_all(data)?;
    Ok(())
}
pub(crate) fn plan(kind: &str, same: bool, rows: Vec<Value>) -> Value {
    let indexes = rows
        .iter()
        .map(|r| num(r, "chapter_index"))
        .collect::<Vec<_>>();
    json!({"kind":kind,"same_source":same,"chapter_count":rows.len(),"chapter_indexes":indexes,"payload":rows})
}
