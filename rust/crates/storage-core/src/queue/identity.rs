//! Bounded legacy EPUB signature from Python GlossaryOperations.
//! This is an identity hint, not a cryptographic integrity/authentication check.
use crate::Result;
use std::{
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
