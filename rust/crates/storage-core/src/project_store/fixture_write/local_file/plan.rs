//! Reuse the frozen-format identity and source-core parsers.
use crate::Result;
use fuul_source_core::{epub_import, file_identity, txt_structure};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::Read;
use std::path::Path;
use zip::ZipArchive;

const MAX_BYTES: u64 = 64 * 1024 * 1024;
const MAX_CHAPTERS: usize = 10_000;

pub(super) struct Chapter {
    pub index: i64,
    pub title: String,
    pub url: String,
    pub text: String,
}

pub(super) struct Plan {
    pub url: String,
    pub external: String,
    pub title: String,
    pub fingerprint: String,
    pub chapters: Vec<Chapter>,
}

fn read_bytes(path: &Path) -> Result<Vec<u8>> {
    let meta = fs::symlink_metadata(path)?;
    if !path.is_absolute()
        || !meta.is_file()
        || meta.file_type().is_symlink()
        || meta.len() == 0
        || meta.len() > MAX_BYTES
    {
        return Err("expected a regular nonempty source file (max 64 MiB)".into());
    }
    let mut bytes = Vec::new();
    File::open(path)?
        .take(MAX_BYTES + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() as u64 != meta.len() {
        return Err("source changed or exceeds byte limit".into());
    }
    Ok(bytes)
}

fn field<'a>(identity: &'a Value, key: &str) -> Result<&'a str> {
    identity[key]
        .as_str()
        .ok_or_else(|| "invalid file identity".into())
}

fn txt(path: &Path, bytes: Vec<u8>, pattern: &str) -> Result<Vec<Chapter>> {
    let text = String::from_utf8(bytes)?;
    let text = text.trim_start_matches('\u{feff}');
    // No implicit flattening of a document when the marker did not match.
    let chapters = if pattern.is_empty() {
        vec![(
            path.file_stem()
                .and_then(|v| v.to_str())
                .unwrap_or("TXT")
                .into(),
            text.into(),
        )]
    } else {
        let markers = txt_structure::scan(text, Some(pattern))?;
        if markers.is_empty() || markers.len() > MAX_CHAPTERS {
            return Err("no matching chapter headings or too many chapters".into());
        }
        let lines = txt_structure::lines(text);
        let has_preamble = lines[..markers[0].line_idx]
            .iter()
            .any(|line| !line.trim().is_empty());
        let chunks = txt_structure::split(text, Some(pattern))?;
        if chunks.len() != markers.len() + usize::from(has_preamble) {
            return Err("empty chapter detected; correct the heading pattern".into());
        }
        chunks
    };
    chapters
        .into_iter()
        .enumerate()
        .map(|(i, (title, text))| {
            let index = i64::try_from(i + 1)?;
            Ok(Chapter {
                index,
                title,
                url: file_identity::chapter_url(path, "txt", index, "")?,
                text,
            })
        })
        .collect()
}

fn epub_budget(path: &Path) -> Result<()> {
    let mut archive = ZipArchive::new(File::open(path)?)?;
    if archive.len() > MAX_CHAPTERS * 4 {
        return Err("EPUB has too many archive entries".into());
    }
    let mut size = 0u64;
    for i in 0..archive.len() {
        size = size
            .checked_add(archive.by_index_raw(i)?.size())
            .ok_or("EPUB size overflow")?;
        if size > MAX_BYTES {
            return Err("EPUB expansion exceeds 64 MiB".into());
        }
    }
    Ok(())
}

fn epub(path: &Path) -> Result<Vec<Chapter>> {
    epub_budget(path)?;
    let candidates = epub_import::inspect_epub(path)?;
    if candidates.is_empty() || candidates.len() > MAX_CHAPTERS {
        return Err("invalid EPUB chapter count".into());
    }
    epub_import::load_epub(path, None)?
        .into_iter()
        .map(|chapter| {
            let index = i64::try_from(chapter.chapter_index)?;
            Ok(Chapter {
                index,
                title: chapter.chapter_title,
                url: file_identity::chapter_url(path, "epub", index, &chapter.internal_path)?,
                text: chapter.source_text,
            })
        })
        .collect()
}

fn validate(chapters: &[Chapter]) -> Result<()> {
    if chapters.is_empty() || chapters.len() > MAX_CHAPTERS {
        return Err("invalid source chapter count".into());
    }
    let mut total = 0usize;
    for (i, chapter) in chapters.iter().enumerate() {
        total = total
            .checked_add(chapter.text.len())
            .ok_or("source size overflow")?;
        if chapter.index != i64::try_from(i + 1)?
            || chapter.title.trim().is_empty()
            || chapter.title.len() > 4096
            || chapter.url.len() > 4096
            || chapter.text.trim().is_empty()
            || total as u64 > MAX_BYTES
        {
            return Err("invalid, empty or oversized chapter".into());
        }
    }
    Ok(())
}

pub(super) fn read(path: &Path, pattern: &str) -> Result<Plan> {
    if pattern.len() > 512 {
        return Err("chapter pattern too long".into());
    }
    let extension = path
        .extension()
        .and_then(|v| v.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let bytes = read_bytes(path)?;
    let digest = Sha256::digest(&bytes);
    let kind = extension.as_str();
    let identity = file_identity::source_identity(path, kind)?;
    let chapters = match kind {
        "txt" => txt(path, bytes, pattern)?,
        "epub" if pattern.is_empty() => epub(path)?,
        _ => return Err("only TXT and EPUB with valid format options supported".into()),
    };
    validate(&chapters)?;
    if Sha256::digest(read_bytes(path)?) != digest
        || file_identity::source_identity(path, kind)? != identity
    {
        return Err("source changed during preview".into());
    }
    let mut hash = Sha256::new();
    hash.update(digest);
    hash.update(serde_json::to_vec(&identity)?);
    hash.update(pattern.as_bytes());
    // Bind the exact parsed chapter sequence as well as file bytes and options.
    for chapter in &chapters {
        hash.update(chapter.index.to_le_bytes());
        for field in [&chapter.title, &chapter.url, &chapter.text] {
            hash.update((field.len() as u64).to_le_bytes());
            hash.update(field.as_bytes());
        }
    }
    Ok(Plan {
        url: field(&identity, "source_url")?.into(),
        external: field(&identity, "external_book_id")?.into(),
        title: field(&identity, "display_title")?.into(),
        fingerprint: format!("{:x}", hash.finalize()),
        chapters,
    })
}

impl Plan {
    pub(super) fn preview(&self) -> Value {
        let rows: Vec<_> = self
            .chapters
            .iter()
            .map(|chapter| json!({
                "index":chapter.index,"title":chapter.title,"characters":chapter.text.chars().count()
            }))
            .collect();
        json!({"fingerprint":self.fingerprint,"title":self.title,"chapters":rows})
    }
}
