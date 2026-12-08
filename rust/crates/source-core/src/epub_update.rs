//! Native staged EPUB update, preserving original members and reference paths.
//! XML-based title rewrite for well-formed XHTML/NCX; unsupported malformed
//! markup fails closed rather than losing edited text or corrupting an archive.
use crate::{
    book_text::{read_member, trim, Result},
    epub_import::normalize_path,
    file_identity::atomic_output,
};
use roxmltree::{Document, Node, ParsingOptions};
use std::{
    collections::{HashMap, HashSet},
    fs::{self, File},
    io::Write,
    ops::Range,
    path::{Path, PathBuf},
};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipArchive, ZipWriter};
pub struct Replacement {
    pub internal_path: String,
    pub file: PathBuf,
}
struct Prepared {
    old: String,
    new: String,
    content: String,
    title: String,
}
fn validate(s: &str) -> Result<String> {
    if s.starts_with(['/', '\\']) || s.contains('\0') {
        return Err("invalid absolute EPUB path".into());
    }
    let s = normalize_path(s);
    if s.is_empty() || s == ".." || s.starts_with("../") {
        return Err("EPUB path escapes package".into());
    }
    Ok(s)
}
fn dir(s: &str) -> &str {
    s.rsplit_once('/').map(|x| x.0).unwrap_or("")
}
fn join(a: &str, b: &str) -> String {
    if a.is_empty() || b.starts_with('/') {
        normalize_path(b)
    } else {
        normalize_path(&format!("{a}/{b}"))
    }
}
fn relative(path: &str, from: &str) -> String {
    let p = path
        .split('/')
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>();
    let f = from
        .split('/')
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>();
    let common = p.iter().zip(&f).take_while(|(a, b)| a == b).count();
    let mut parts = vec![".."; f.len() - common];
    parts.extend_from_slice(&p[common..]);
    if parts.is_empty() {
        ".".into()
    } else {
        parts.join("/")
    }
}
fn target(path: &str, href: &str) -> Option<String> {
    let s = href.split(['#', '?']).next().unwrap_or("");
    if s.is_empty() || s.contains("://") || s.starts_with("data:") || s.starts_with("mailto:") {
        None
    } else {
        Some(join(dir(path), s))
    }
}
fn parse(s: &str) -> Result<Document<'_>> {
    Ok(Document::parse_with_options(
        s,
        ParsingOptions {
            allow_dtd: true,
            ..Default::default()
        },
    )?)
}
fn tag(n: Node<'_, '_>, name: &str) -> bool {
    n.is_element() && n.tag_name().name().eq_ignore_ascii_case(name)
}
fn text(n: Node<'_, '_>) -> String {
    n.descendants()
        .filter(|n| n.is_text())
        .filter_map(|n| n.text())
        .collect::<String>()
        .trim()
        .to_owned()
}
fn escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}
fn heading(s: &str) -> Result<String> {
    let doc = parse(s)?;
    Ok(doc
        .descendants()
        .find(|n| tag(*n, "h1"))
        .or_else(|| doc.descendants().find(|n| tag(*n, "h2")))
        .map(text)
        .unwrap_or_default())
}
fn start_tag_end(s: &str) -> Result<usize> {
    let mut quote = None;
    for (i, c) in s.char_indices() {
        match quote {
            Some(q) if c == q => quote = None,
            Some(_) => {}
            None if matches!(c, '\'' | '"') => quote = Some(c),
            None if c == '>' => return Ok(i),
            _ => {}
        }
    }
    Err("invalid XML start tag".into())
}
fn inner_edit(s: &str, n: Node<'_, '_>, value: &str) -> Result<(Range<usize>, String)> {
    let r = n.range();
    let raw = &s[r.clone()];
    let end = start_tag_end(raw)?;
    if raw[..end].ends_with('/') {
        let start = raw[..end - 1].trim_end();
        let name = start[1..]
            .split_whitespace()
            .next()
            .ok_or("missing tag name")?;
        Ok((r, format!("{start}>{}</{name}>", escape(value))))
    } else {
        let close = raw.rfind("</").ok_or("missing end tag")?;
        Ok((r.start + end + 1..r.start + close, escape(value)))
    }
}
fn apply(s: &str, mut edits: Vec<(Range<usize>, String)>) -> Result<String> {
    edits.sort_by_key(|(r, _)| r.start);
    if edits.windows(2).any(|p| p[0].0.end > p[1].0.start) {
        return Err("overlapping EPUB title edits".into());
    }
    let mut out = s.to_owned();
    for (r, value) in edits.into_iter().rev() {
        out.replace_range(r, &value);
    }
    Ok(out)
}
fn title_update(s: &str, title: &str) -> Result<String> {
    if title.is_empty() {
        return Ok(s.to_owned());
    }
    let d = parse(s)?;
    if let Some(n) = d.descendants().find(|n| tag(*n, "title")) {
        return apply(s, vec![inner_edit(s, n, title)?]);
    }
    if let Some(n) = d.descendants().find(|n| tag(*n, "head")) {
        let r = n.range();
        let raw = &s[r.clone()];
        let close = raw.rfind("</").ok_or("invalid or empty head")?;
        let p = r.start + close;
        return apply(s, vec![(p..p, format!("<title>{}</title>", escape(title)))]);
    }
    Ok(s.to_owned())
}
fn navigation(s: &str, path: &str, titles: &HashMap<String, String>, ncx: bool) -> Result<String> {
    let d = parse(s)?;
    let mut edits = Vec::new();
    let mut seen = HashSet::new();
    if ncx {
        for n in d.descendants().filter(|n| tag(*n, "content")) {
            let Some(title) = n
                .attribute("src")
                .and_then(|href| target(path, href))
                .and_then(|p| titles.get(&p))
            else {
                continue;
            };
            if let Some(t) = n
                .ancestors()
                .find(|n| tag(*n, "navPoint"))
                .and_then(|n| n.descendants().find(|n| tag(*n, "text")))
            {
                if seen.insert(t.range().start) {
                    edits.push(inner_edit(s, t, title)?);
                }
            }
        }
    } else {
        for n in d.descendants().filter(|n| tag(*n, "a")) {
            if let Some(title) = n
                .attribute("href")
                .and_then(|href| target(path, href))
                .and_then(|p| titles.get(&p))
            {
                edits.push(inner_edit(s, n, title)?);
            }
        }
    }
    apply(s, edits)
}
fn rewrite(
    s: &str,
    path: &str,
    pairs: &[Prepared],
    titles: &HashMap<String, String>,
) -> Result<String> {
    let from = dir(path);
    let mut refs = pairs
        .iter()
        .map(|p| (relative(&p.old, from), relative(&p.new, from)))
        .filter(|(a, b)| a != b)
        .collect::<Vec<_>>();
    refs.sort_by_key(|(a, _)| std::cmp::Reverse(a.len()));
    // Original Python applies relative-path substitutions to UTF-8 members.
    let mut out = s.to_owned();
    for (a, b) in refs {
        out = out.replace(&a, &b);
    }
    let lower = path.rsplit('/').next().unwrap_or(path).to_ascii_lowercase();
    if !titles.is_empty() && lower.ends_with(".ncx") {
        out = navigation(&out, path, titles, true)?;
    } else if !titles.is_empty()
        && (lower.contains("nav") || lower.contains("toc"))
        && out.contains("<nav")
    {
        out = navigation(&out, path, titles, false)?;
    }
    Ok(out)
}
struct UpdatePlan {
    pairs: Vec<Prepared>,
    old_paths: HashSet<String>,
    titles: HashMap<String, String>,
}

fn prepare_replacements(replacements: &[Replacement]) -> Result<UpdatePlan> {
    let mut pairs = Vec::new();
    let mut old_paths = HashSet::new();
    let mut new_paths = HashSet::new();
    let mut titles = HashMap::new();
    for r in replacements {
        let old = validate(&r.internal_path)?;
        if !old_paths.insert(old.clone()) {
            return Err("duplicate EPUB replacement".into());
        }
        let filename = r
            .file
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or("invalid replacement filename")?;
        let new = validate(&join(dir(&old), filename))?;
        if !new_paths.insert(new.clone()) {
            return Err("duplicate replacement destination".into());
        }
        let content = fs::read_to_string(&r.file)?;
        let title = heading(&content)?;
        let content = title_update(&content, &title)?;
        if !title.is_empty() {
            titles.insert(new.clone(), title.clone());
        }
        pairs.push(Prepared {
            old,
            new,
            content,
            title,
        });
    }
    Ok(UpdatePlan {
        pairs,
        old_paths,
        titles,
    })
}

type ArchiveEntry = (String, String, bool, CompressionMethod);

fn validate_entries(source: &mut ZipArchive<File>, plan: &UpdatePlan) -> Result<Vec<ArchiveEntry>> {
    let old_paths = &plan.old_paths;
    let pairs = &plan.pairs;
    let mut names = HashSet::new();
    let mut entries = Vec::new();
    for i in 0..source.len() {
        let m = source.by_index(i)?;
        let name = m.name().to_owned();
        let path = validate(&name)?;
        if !names.insert(path.clone()) {
            return Err("duplicate EPUB member".into());
        }
        entries.push((name, path, m.is_dir(), m.compression()));
    }
    for p in pairs {
        if !names.contains(&p.old) {
            return Err("replacement target not found".into());
        }
        if names.contains(&p.new) && !old_paths.contains(&p.new) {
            return Err("replacement collides with retained EPUB member".into());
        }
        if p.old == "mimetype"
            || p.new == "mimetype"
            || p.old.starts_with("META-INF/")
            || p.new.starts_with("META-INF/")
        {
            return Err("cannot replace EPUB package metadata as a chapter".into());
        }
    }
    Ok(entries)
}

fn write_update(
    file: File,
    mut source: ZipArchive<File>,
    entries: Vec<ArchiveEntry>,
    plan: UpdatePlan,
) -> Result<()> {
    let UpdatePlan {
        pairs,
        old_paths,
        titles,
    } = plan;
    let mut z = ZipWriter::new(file);
    for (name, path, is_dir, compression) in entries {
        if old_paths.contains(&path) {
            continue;
        }
        let options = SimpleFileOptions::default().compression_method(
            if compression == CompressionMethod::Stored {
                CompressionMethod::Stored
            } else {
                CompressionMethod::Deflated
            },
        );
        if is_dir {
            z.add_directory(&name, options)?;
            continue;
        }
        let bytes = read_member(&mut source, &name)?;
        let bytes = match std::str::from_utf8(&bytes) {
            Ok(s) if path != "mimetype" => rewrite(s, &path, &pairs, &titles)?.into_bytes(),
            _ => bytes,
        };
        z.start_file(&name, options)?;
        z.write_all(&bytes)?;
    }
    for p in pairs {
        z.start_file(
            &p.new,
            SimpleFileOptions::default().compression_method(CompressionMethod::Deflated),
        )?;
        z.write_all(p.content.as_bytes())?;
    }
    z.finish()?.sync_all()?;
    drop(source);
    Ok(())
}

pub fn update(original: &Path, output: &Path, replacements: &[Replacement]) -> Result<()> {
    let plan = prepare_replacements(replacements)?;
    let mut source = ZipArchive::new(File::open(original)?)?;
    let entries = validate_entries(&mut source, &plan)?;
    // The staging closure owns the input handle and releases it before Windows replaces the file.
    atomic_output(output, move |file| {
        write_update(file, source, entries, plan)
    })
}
