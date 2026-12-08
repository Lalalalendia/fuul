//! Stable file identity compatible with original file-source URLs and fingerprints.
use crate::book_text::{convert_document, lf, trim, ConvertedDocument, Result};
use regex::Regex;
use serde_json::{json, Value};
use sha1::{Digest, Sha1};
use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
    sync::OnceLock,
    time::{SystemTime, UNIX_EPOCH},
};
fn sha(s: &str, n: usize) -> String {
    format!("{:x}", Sha1::digest(s.as_bytes()))[..n].to_owned()
}
fn absolute(path: &Path) -> Result<PathBuf> {
    let p = if path.is_absolute() {
        path.to_owned()
    } else {
        std::env::current_dir()?.join(path)
    };
    fn resolve(p: &Path) -> Result<PathBuf> {
        match fs::canonicalize(p) {
            Ok(p) => Ok(p),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                let name = p.file_name().ok_or("Cannot resolve missing path")?;
                let parent = p.parent().ok_or("Missing parent")?;
                Ok(resolve(parent)?.join(name))
            }
            Err(e) => Err(e.into()),
        }
    }
    let p = resolve(&p)?;
    #[cfg(windows)]
    {
        let s = p.to_str().ok_or("non-Unicode path")?;
        if let Some(tail) = s.strip_prefix(r"\\?\UNC\") {
            return Ok(PathBuf::from(format!(r"\\{tail}")));
        }
        if let Some(tail) = s.strip_prefix(r"\\?\") {
            return Ok(PathBuf::from(tail));
        }
    }
    Ok(p)
}
fn path_text(p: &Path) -> Result<&str> {
    p.to_str().ok_or_else(|| "non-Unicode file path".into())
}
fn quote(s: &str, slash: bool) -> String {
    let mut out = String::new();
    for b in s.bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b'~') || slash && b == b'/'
        {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}
fn uri(p: &Path) -> Result<String> {
    let s = path_text(p)?;
    #[cfg(windows)]
    {
        let slash = s.replace('\\', "/");
        if let Some(tail) = slash.strip_prefix("//") {
            return Ok(format!("file://{}", quote(tail, true)));
        }
        if slash.as_bytes().get(1) == Some(&b':') {
            return Ok(format!(
                "file:///{}:{}",
                &slash[..1],
                quote(&slash[2..], true)
            ));
        }
        return Err("unsupported Windows path".into());
    }
    #[cfg(not(windows))]
    {
        Ok(format!("file://{}", quote(s, true)))
    }
}
fn ns(t: SystemTime) -> i128 {
    match t.duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_nanos() as i128,
        Err(e) => -(e.duration().as_nanos() as i128),
    }
}
fn prefix(path: &Path, kind: &str) -> Result<String> {
    match kind {
        "epub" => Ok(String::new()),
        "txt" => Ok("txt|".into()),
        "document" => Ok(format!(
            "{}|",
            path.extension()
                .and_then(|s| s.to_str())
                .filter(|s| !s.is_empty())
                .unwrap_or("document")
                .to_lowercase()
        )),
        _ => Err("unknown source format".into()),
    }
}
pub fn source_identity(path: &Path, kind: &str) -> Result<Value> {
    let path = absolute(path)?;
    let s = path_text(&path)?;
    let pre = prefix(&path, kind)?;
    let seed = match fs::metadata(&path).and_then(|m| Ok((m.len(), m.modified()?))) {
        Ok((len, t)) => format!("{pre}{s}|{len}|{}", ns(t)),
        Err(_) => format!("{pre}{s}"),
    };
    let default = match kind {
        "epub" => "EPUB".to_owned(),
        "txt" => "TXT".to_owned(),
        _ => pre.trim_end_matches('|').to_uppercase(),
    };
    Ok(
        json!({"source_url":uri(&path)?,"domain":"file","external_book_id":sha(&seed,20),"display_title":path.file_stem().and_then(|s|s.to_str()).filter(|s|!s.is_empty()).unwrap_or(&default)}),
    )
}
pub fn chapter_url(path: &Path, kind: &str, index: i64, internal: &str) -> Result<String> {
    let path = absolute(path)?;
    let token = sha(path_text(&path)?, 16);
    match kind {
        "epub" => Ok(format!("epub://{token}/{}", quote(internal, true))),
        "txt" | "document" => Ok(format!("{kind}://{token}/chapter/{:06}", index.max(1))),
        _ => Err("unknown source format".into()),
    }
}
pub fn remap(path: &Path, kind: &str, rows: &[Value]) -> Result<Vec<Value>> {
    if !matches!(kind, "txt" | "document") {
        return Err("only document remapping supported".into());
    }
    let mut result = Vec::new();
    for row in rows {
        let index = row
            .get("chapter_index")
            .and_then(Value::as_i64)
            .unwrap_or(0);
        if index <= 0 {
            continue;
        }
        let mut row = row.clone();
        let obj = row.as_object_mut().ok_or("invalid row")?;
        obj.insert(
            "chapter_url".into(),
            json!(chapter_url(path, kind, index, "")?),
        );
        obj.insert("internal_path".into(), json!(""));
        result.push(row);
    }
    Ok(result)
}
pub fn imported_translation_identity(db: &Path, pid: i64) -> Result<Value> {
    if pid <= 0 {
        return Err("Некорректный проект".into());
    }
    let path = absolute(db)?
        .parent()
        .ok_or("database parent missing")?
        .join("imported_translations")
        .join(format!("project_{pid}.txt"));
    Ok(
        json!({"domain":"file","external_book_id":format!("prepared-translations-project-{pid}"),"source_url":uri(&path)?,"display_title":"Готовые переводы"}),
    )
}
/// Stage in the destination directory. On error the prior target remains unchanged.
pub fn atomic_output<F>(path: &Path, write: F) -> Result<()>
where
    F: FnOnce(fs::File) -> Result<()>,
{
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    let name = path
        .file_name()
        .ok_or("missing output file name")?
        .to_string_lossy();
    let mut n = 0u32;
    let (tmp, file) = loop {
        let tmp = parent.join(format!(".{name}.fuul-{}-{n}.partial", std::process::id()));
        match fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&tmp)
        {
            Ok(file) => break (tmp, file),
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
                n = n.checked_add(1).ok_or("too many staging files")?;
            }
            Err(e) => return Err(e.into()),
        }
    };
    let result = write(file).and_then(|_| {
        fs::rename(&tmp, path)?;
        Ok(())
    });
    if result.is_err() {
        let _ = fs::remove_file(tmp);
    }
    result
}
pub fn prepare_document(
    path: &Path,
    output_dir: &Path,
) -> Result<(PathBuf, ConvertedDocument, bool)> {
    let d = convert_document(path)?;
    let suffix = path
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if matches!(suffix.as_str(), "txt" | "text") {
        let raw = fs::read(path)?;
        if d.text == trim(&lf(&String::from_utf8_lossy(&raw))) {
            return Ok((path.to_owned(), d, false));
        }
    }
    static RE: OnceLock<Regex> = OnceLock::new();
    let stem = path.file_stem().and_then(|s| s.to_str()).unwrap_or("");
    let safe = RE
        .get_or_init(|| Regex::new(r"[^0-9A-Za-zА-Яа-я_. -]+").unwrap())
        .replace_all(stem, "_");
    let safe = safe.trim_matches([' ', '．', '.', '_']); // ASCII trim rule; full-width dots are already replaced by regex
    let safe = if safe.is_empty() { "document" } else { safe };
    fs::create_dir_all(output_dir)?;
    let target = output_dir.join(format!("{safe}__n21_import.txt"));
    atomic_output(&target, |mut f| {
        f.write_all(d.text.as_bytes())?;
        f.sync_all()?;
        Ok(())
    })?;
    Ok((target, d, true))
}
