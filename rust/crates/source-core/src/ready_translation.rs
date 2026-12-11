//! Prepared translation import; no upload, provider credentials or DB mutation.
//! Uses the existing chapter number parser; explicit chapter numbers outrank file position.
use crate::{
    book_text::{convert_document, lf, trim, Result},
    chapter_numbers::extract_chapter_number_smart,
    epub_import::load_epub,
};
use regex::Regex;
use serde_json::{json, Value};
use std::{
    cmp::Ordering,
    path::{Path, PathBuf},
    sync::OnceLock,
};
fn escape_body(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}
pub fn text_to_html(text: &str) -> String {
    let normalized = lf(text);
    let parts = normalized
        .split("\n\n")
        .map(|part| part.trim_matches('\n'))
        .filter(|part| !trim(part).is_empty())
        .map(|part| format!("<p>{}</p>", escape_body(part).replace('\n', "<br />\n")))
        .collect::<Vec<_>>();
    if parts.is_empty() {
        "<p></p>".into()
    } else {
        parts.join("\n")
    }
}
pub fn suggested_index(title: &str, fallback: i64) -> Result<i64> {
    if let Some(number) = extract_chapter_number_smart(trim(title))? {
        if number > 0 {
            return Ok(number);
        }
    }
    static RE: OnceLock<Regex> = OnceLock::new();
    if let Some(c) = RE
        .get_or_init(|| Regex::new(r"^\s*0*(\d{1,6})\s*[.)_\- ]").unwrap())
        .captures(title)
    {
        if let Ok(n) = c[1].parse::<i64>() {
            if n > 0 {
                return Ok(n);
            }
        }
    }
    Ok(fallback.max(1))
}
pub fn make_candidate(title: &str, body: &str, ordinal: i64, origin: &str) -> Result<Value> {
    let body = trim(&lf(body)).to_owned();
    if body.is_empty() {
        return Err("Пустой перевод".into());
    }
    let title = if trim(title).is_empty() {
        format!("Глава {ordinal}")
    } else {
        trim(title).to_owned()
    };
    Ok(
        json!({"candidate_id":ordinal,"chapter_index":suggested_index(&title,ordinal)?,"chapter_title":title,
        "translated_text":body,"translated_html":text_to_html(&body),"origin":origin,"chars":body.chars().count()}),
    )
}
fn natural_cmp(a: &Path, b: &Path) -> Ordering {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r"[0-9]+|[^0-9]+").unwrap());
    let a = a
        .file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .to_lowercase();
    let b = b
        .file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .to_lowercase();
    let mut xs = re.find_iter(&a);
    let mut ys = re.find_iter(&b);
    loop {
        match (xs.next(), ys.next()) {
            (None, None) => return Ordering::Equal,
            (None, Some(_)) => return Ordering::Less,
            (Some(_), None) => return Ordering::Greater,
            (Some(x), Some(y)) => {
                let x = x.as_str();
                let y = y.as_str();
                let ord = if x.as_bytes()[0].is_ascii_digit() && y.as_bytes()[0].is_ascii_digit() {
                    let x = x.trim_start_matches('0');
                    let y = y.trim_start_matches('0');
                    x.len().cmp(&y.len()).then_with(|| x.cmp(y))
                } else {
                    x.cmp(y)
                };
                if ord != Ordering::Equal {
                    return ord;
                }
            }
        }
    }
}
pub fn load_documents(paths: &[PathBuf]) -> Result<Vec<Value>> {
    let mut files = paths.to_vec();
    files.sort_by(|a, b| natural_cmp(a, b));
    let mut out = Vec::new();
    for (i, path) in files.iter().enumerate() {
        if path
            .extension()
            .and_then(|s| s.to_str())
            .is_some_and(|s| s.eq_ignore_ascii_case("epub"))
        {
            return Err("Несколько EPUB не объединяются".into());
        }
        let ordinal = (i + 1) as i64;
        let converted = convert_document(path)?;
        let title = path
            .file_stem()
            .unwrap_or_default()
            .to_string_lossy()
            .replace('_', " ");
        let title = if trim(&title).is_empty() {
            format!("Глава {ordinal}")
        } else {
            trim(&title).to_owned()
        };
        let mut body = converted.text;
        if let Some((first, rest)) = body.split_once('\n') {
            if extract_chapter_number_smart(first)? == Some(suggested_index(&title, ordinal)?) {
                body = trim(rest).to_owned();
            }
        }
        out.push(make_candidate(
            &title,
            &body,
            ordinal,
            &path.file_name().unwrap_or_default().to_string_lossy(),
        )?);
    }
    Ok(out)
}
pub fn load_ready_epub(path: &Path) -> Result<Vec<Value>> {
    let chapters = load_epub(path, None)?;
    let mut out = Vec::new();
    for row in chapters {
        if trim(&row.source_text).is_empty() {
            continue;
        }
        let origin = format!(
            "{} / {}",
            path.file_name().unwrap_or_default().to_string_lossy(),
            row.internal_path
        );
        out.push(make_candidate(
            &row.chapter_title,
            &row.source_text,
            row.chapter_index as i64,
            &origin,
        )?);
    }
    if out.is_empty() {
        return Err("Нет непустых глав в EPUB".into());
    }
    Ok(out)
}
fn string(v: &Value, key: &str) -> String {
    v.get(key).and_then(Value::as_str).unwrap_or("").to_owned()
}
pub fn import_as_html(items: &[Value]) -> Result<Vec<Value>> {
    let mut result = Vec::new();
    for item in items {
        let index = item
            .get("chapter_index")
            .and_then(Value::as_i64)
            .ok_or("Номер главы должен быть целым")?;
        if index <= 0 {
            return Err("Номер главы должен быть больше нуля".into());
        }
        let title = string(item, "chapter_title");
        let title = if trim(&title).is_empty() {
            format!("Глава {index}")
        } else {
            trim(&title).to_owned()
        };
        let body = string(item, "translated_text");
        let body = trim(&body);
        if body.is_empty() {
            return Err("Пустой перевод главы".into());
        }
        let conflict = string(item, "on_conflict");
        let conflict = if conflict.is_empty() {
            "skip"
        } else {
            &conflict
        };
        let escaped = escape_body(&title)
            .replace('"', "&quot;")
            .replace('\'', "&#x27;");
        result.push(json!({"chapter_index":index,"chapter_title":title,"translated_text":body,
            "translated_html":format!("<h2>{escaped}</h2>\n{}",text_to_html(body)),
            "on_conflict":conflict,"expected_translation_hash":string(item,"expected_translation_hash")}));
    }
    Ok(result)
}

/// The original Boosty dialog accepts one EPUB or documents representing
/// individual chapters. A multi-chapter non-EPUB requires reviewed boundaries.
pub fn load_ready_files(paths: &[PathBuf]) -> Result<Vec<Value>> {
    if paths.is_empty() {
        return Err("no selected ready translation files".into());
    }
    if paths.len() == 1
        && paths[0]
            .extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("epub"))
    {
        return load_ready_epub(&paths[0]);
    }
    load_documents(paths)
}

/// Use the text from the same converted document shown in the boundary editor.
/// No silent automatic split or silent discard of a nonempty preamble.
pub fn reviewed_book_candidates(
    text: &str,
    boundaries: Vec<crate::txt_structure::Boundary>,
    origin: &str,
    discard_preamble: bool,
) -> Result<Vec<Value>> {
    let editor = crate::txt_structure::Editor::new(text, boundaries)?;
    let first = editor
        .boundaries()
        .first()
        .ok_or("no reviewed chapter boundaries")?;
    if !discard_preamble
        && crate::txt_structure::lines(text)[..first.line_idx]
            .iter()
            .any(|line| !trim(line).is_empty())
    {
        return Err("review or explicitly discard text before the first chapter".into());
    }
    let mut candidates = Vec::new();
    for (index, (title, body)) in editor.assemble().into_iter().enumerate() {
        candidates.push(make_candidate(
            &title,
            &body,
            i64::try_from(index + 1)?,
            origin,
        )?);
    }
    Ok(candidates)
}

#[cfg(test)]
mod ready_file_tests;
