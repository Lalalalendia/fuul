//! Bounded legacy EPUB signature from Python GlossaryOperations.
//! This is an identity hint, not a cryptographic integrity/authentication check.
use crate::Result;
use fuul_source_core::{chapter_context::sha, epub_import};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs::File,
    io::{Read, Seek, SeekFrom},
    path::Path,
};

pub fn epub_signature(path: &Path) -> Result<String> {
    let mut file = File::open(path)?;
    let metadata = file.metadata()?;
    if !metadata.is_file() {
        return Err("EPUB source is not a regular file".into());
    }
    let size = metadata.len();
    let mut data = size.to_string().into_bytes();
    let mut head = vec![0_u8; usize::try_from(size.min(8192))?];
    file.read_exact(&mut head)?;
    data.extend_from_slice(&head);
    if size > 16384 {
        file.seek(SeekFrom::End(-8192))?;
        let mut tail = [0_u8; 8192];
        file.read_exact(&mut tail)?;
        data.extend_from_slice(&tail);
    }
    if file.metadata()?.len() != size {
        return Err("EPUB changed while computing identity".into());
    }
    Ok(format!("{:x}", md5::compute(data)))
}

/// Guard against accidentally selecting the source book as a snapshot target.
pub(crate) fn separate_target(path: &Path, epub: &Path) -> Result<()> {
    let source = epub.canonicalize()?;
    if path == epub || path.canonicalize().ok().as_ref() == Some(&source) {
        return Err("snapshot must not overwrite the source EPUB".into());
    }
    Ok(())
}

/// Exact per-chapter source identity for a paid EPUB batch.
#[derive(Debug, PartialEq, Eq)]
pub struct BatchSource {
    pub epub: String,
    pub chapters: Vec<(String, String)>,
}

impl BatchSource {
    pub fn load(payload: &Value) -> Result<Self> {
        if payload[0] != "epub_batch" {
            return Err("not an EPUB batch".into());
        }
        let epub = payload[1]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("missing batch EPUB")?;
        let paths = payload[2]
            .as_array()
            .filter(|v| !v.is_empty())
            .ok_or("empty batch")?;
        let mut seen = HashSet::new();
        let mut chapters = Vec::new();
        for path in paths {
            let path = path
                .as_str()
                .filter(|s| !s.is_empty())
                .ok_or("invalid batch chapter")?;
            if !seen.insert(path.replace('\\', "/")) {
                return Err("duplicate batch chapter".into());
            }
            let raw = epub_import::read_original_chapter(Path::new(epub), path)?;
            chapters.push((path.to_owned(), raw));
        }
        Ok(Self {
            epub: epub.to_owned(),
            chapters,
        })
    }

    pub fn hashes(&self) -> Value {
        json!(self
            .chapters
            .iter()
            .map(|(path, source)| json!([path, sha(source)]))
            .collect::<Vec<_>>())
    }
}
