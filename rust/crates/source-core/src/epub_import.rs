//! EPUB inspection and selected chapter loading; archive member identity is preserved.
//! The caller supplies file-source identity and persists selected rows through storage-core.
use crate::{
    book_text::{decode_ignore, epub_title_body, read_member, xml_string, Result},
    chapter_numbers::extract_chapter_number_smart,
    chapter_order::{canonical_indices, ChapterEntry},
};
use roxmltree::Document;
use std::{
    collections::{BTreeSet, HashMap},
    fs::File,
    io::Read,
    path::Path,
};
use zip::ZipArchive;

#[derive(Clone, Debug)]
pub struct Candidate {
    pub internal_path: String,
    pub title: String,
    pub estimated_chars: u64,
}
#[derive(Clone, Debug)]
pub struct Chapter {
    pub chapter_index: usize,
    pub internal_path: String,
    pub chapter_title: String,
    pub source_text: String,
}
pub(crate) fn normalize_path(s: &str) -> String {
    let replaced = s.replace('\\', "/");
    let mut parts: Vec<&str> = Vec::new();
    for p in replaced.split('/') {
        match p {
            "" | "." => {}
            ".." => {
                if parts.last().is_some_and(|x| *x != "..") {
                    parts.pop();
                } else {
                    parts.push(p);
                }
            }
            _ => parts.push(p),
        }
    }
    parts.join("/")
}
pub(crate) fn opf_path(zip: &mut ZipArchive<File>, names: &[String]) -> Result<String> {
    if let Ok(bytes) = read_member(zip, "META-INF/container.xml") {
        if let Ok(xml) = xml_string(&bytes) {
            if let Ok(doc) = Document::parse(&xml) {
                if let Some(path) = doc
                    .descendants()
                    .find(|n| {
                        n.has_tag_name((
                            "urn:oasis:names:tc:opendocument:xmlns:container",
                            "rootfile",
                        ))
                    })
                    .and_then(|n| n.attribute("full-path"))
                    .filter(|p| !p.is_empty())
                {
                    return Ok(normalize_path(path));
                }
            }
        }
    }
    let opf: Vec<_> = names
        .iter()
        .filter(|n| n.to_ascii_lowercase().ends_with(".opf"))
        .collect();
    if opf.len() != 1 {
        return Err("OPF not uniquely found".into());
    }
    Ok(normalize_path(opf[0]))
}
fn spine_order(zip: &mut ZipArchive<File>, names: &[String]) -> Result<Vec<String>> {
    let opf = opf_path(zip, names)?;
    let xml = xml_string(&read_member(zip, &opf)?)?;
    let doc = Document::parse(&xml)?;
    let dir = opf.rsplit_once('/').map(|x| x.0).unwrap_or("");
    const NS: &str = "http://www.idpf.org/2007/opf";
    let mut manifest = HashMap::new();
    for n in doc.descendants().filter(|n| {
        n.has_tag_name((NS, "item")) && n.parent().is_some_and(|p| p.has_tag_name((NS, "manifest")))
    }) {
        if let (Some(id), Some(href)) = (n.attribute("id"), n.attribute("href")) {
            if id.is_empty() || href.is_empty() {
                continue;
            }
            let href = href.split('#').next().unwrap_or("");
            let joined = if href.starts_with('/') || dir.is_empty() {
                href.to_owned()
            } else {
                format!("{dir}/{href}")
            };
            manifest.insert(id, normalize_path(&joined));
        }
    }
    Ok(doc
        .descendants()
        .filter(|n| {
            n.has_tag_name((NS, "itemref"))
                && n.parent().is_some_and(|p| p.has_tag_name((NS, "spine")))
        })
        .filter_map(|n| {
            n.attribute("idref")
                .and_then(|id| manifest.get(id))
                .cloned()
        })
        .collect())
}
fn filename(s: &str) -> &str {
    s.rsplit('/').next().unwrap_or(s)
}
fn sort_key(name: &str) -> (bool, usize, String, String, String) {
    let digits = filename(name)
        .chars()
        .skip_while(|c| !c.is_ascii_digit())
        .take_while(|c| c.is_ascii_digit())
        .collect::<String>();
    let n = digits.trim_start_matches('0');
    (
        digits.is_empty(),
        n.len(),
        n.to_owned(),
        name.to_lowercase(),
        name.to_owned(),
    )
}
fn fallback(name: &str) -> String {
    filename(name)
        .rsplit_once('.')
        .map(|x| x.0)
        .unwrap_or(filename(name))
        .to_owned()
}
fn preview(zip: &mut ZipArchive<File>, name: &str, max: usize) -> Result<(Vec<u8>, u64)> {
    let member = zip.by_name(name)?;
    let size = member.size();
    let mut bytes = Vec::new();
    member.take(max as u64).read_to_end(&mut bytes)?;
    Ok((bytes, size))
}
fn inspect(zip: &mut ZipArchive<File>) -> Result<Vec<Candidate>> {
    let names: Vec<String> = zip.file_names().map(str::to_owned).collect();
    let mut chapters = BTreeSet::new();
    for n in &names {
        let lower = n.to_ascii_lowercase();
        if n.starts_with("__MACOSX")
            || ![".html", ".xhtml", ".htm"]
                .iter()
                .any(|ext| lower.ends_with(ext))
            || matches!(filename(&lower), "nav.xhtml" | "toc.html" | "cover.xhtml")
        {
            continue;
        }
        if let Ok((sample, _)) = preview(zip, n, 1024) {
            let sample = decode_ignore(&sample);
            if sample.contains("<nav") && sample.contains("epub:type=\"toc\"") {
                continue;
            }
        }
        chapters.insert(n.to_owned());
    }
    let mut order = spine_order(zip, &names).unwrap_or_default();
    order.retain(|n| chapters.contains(n));
    let mut rest: Vec<String> = chapters
        .into_iter()
        .filter(|n| !order.contains(n))
        .collect();
    rest.sort_by_key(|n| sort_key(n));
    order.extend(rest);
    let mut rows = Vec::new();
    for name in order {
        if let Ok((raw, size)) = preview(zip, &name, 65536) {
            let (title, _) = epub_title_body(&String::from_utf8_lossy(&raw), &fallback(&name));
            rows.push(Candidate {
                internal_path: name,
                title,
                estimated_chars: size,
            });
        }
    }
    let entries = rows
        .iter()
        .map(|row| {
            Ok(ChapterEntry {
                title_number: extract_chapter_number_smart(&row.title)?,
                chapter_index: None,
            })
        })
        .collect::<Result<Vec<_>>>()?;
    let (indices, _) = canonical_indices(&entries);
    Ok(indices.into_iter().map(|i| rows[i].clone()).collect())
}
pub fn inspect_epub(path: &Path) -> Result<Vec<Candidate>> {
    inspect(&mut ZipArchive::new(File::open(path)?)?)
}
pub fn load_epub(path: &Path, selected: Option<&[String]>) -> Result<Vec<Chapter>> {
    let mut zip = ZipArchive::new(File::open(path)?)?;
    let rows = inspect(&mut zip)?;
    let mut out = Vec::new();
    for (i, row) in rows.iter().enumerate() {
        if selected.is_some_and(|s| !s.contains(&row.internal_path)) {
            continue;
        }
        let raw = read_member(&mut zip, &row.internal_path)?;
        let (chapter_title, source_text) = epub_title_body(
            &String::from_utf8_lossy(&raw),
            &fallback(&row.internal_path),
        );
        out.push(Chapter {
            chapter_index: i + 1,
            internal_path: row.internal_path.clone(),
            chapter_title,
            source_text,
        });
    }
    Ok(out)
}

/// Read the exact original XHTML member of an EPUB. Reuse the bounded
/// archive reader and the original Python UTF-8 ignore decoding policy.
pub fn read_original_chapter(path: &Path, internal_path: &str) -> Result<String> {
    let mut zip = ZipArchive::new(File::open(path)?)?;
    Ok(decode_ignore(&read_member(&mut zip, internal_path)?))
}
