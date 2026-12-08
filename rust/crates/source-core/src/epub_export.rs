//! EPUB 2 archive creator. No network, external command, or project DB mutation.
use crate::{
    book_text::{read_member, Result},
    epub_import::{normalize_path, opf_path},
    file_identity::atomic_output,
};
use std::{collections::HashSet, fs::File, io::Write, path::Path};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipArchive, ZipWriter};
pub struct Chapter {
    pub filename: String,
    pub content: String,
    pub title: String,
}
pub struct Resource {
    pub filename: String,
    pub content: Vec<u8>,
    pub media_type: String,
}
pub struct Cover {
    pub extension: String,
    pub content: Vec<u8>,
    pub media_type: String,
}
pub struct Book {
    pub title: String,
    pub author: String,
    pub language: String,
    pub uuid: String,
    pub chapters: Vec<Chapter>,
    pub resources: Vec<Resource>,
    pub cover: Option<Cover>,
}
fn text(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}
fn attr(s: &str) -> String {
    text(s).replace('"', "&quot;").replace('\'', "&apos;")
}
fn validated(name: &str) -> Result<String> {
    // Reject package escapes rather than silently normalizing a malicious path.
    if name.starts_with('/') || name.starts_with('\\') {
        return Err("absolute EPUB path".into());
    }
    let name = normalize_path(name);
    if name.is_empty() || name == ".." || name.starts_with("../") || name.contains('\0') {
        return Err("invalid EPUB path".into());
    }
    Ok(name)
}
pub fn media_type(name: &str) -> &'static str {
    match name
        .rsplit('.')
        .next()
        .unwrap_or("")
        .to_ascii_lowercase()
        .as_str()
    {
        "woff" => "font/woff",
        "woff2" => "font/woff2",
        "ttf" => "font/ttf",
        "otf" => "font/otf",
        "svg" => "image/svg+xml",
        "js" => "application/javascript",
        "css" => "text/css",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "gif" => "image/gif",
        "webp" => "image/webp",
        "bmp" => "image/bmp",
        "ico" => "image/vnd.microsoft.icon",
        "xml" => "application/xml",
        "txt" => "text/plain",
        "mp3" => "audio/mpeg",
        "mp4" => "video/mp4",
        "pdf" => "application/pdf",
        _ => "application/octet-stream",
    }
}
pub fn import_resources(path: &Path) -> Result<(String, Vec<Resource>)> {
    let mut zip = ZipArchive::new(File::open(path)?)?;
    let mut names = Vec::new();
    for i in 0..zip.len() {
        let m = zip.by_index(i)?;
        if !m.is_dir() {
            names.push(m.name().to_owned());
        }
    }
    let package = opf_path(&mut zip, &names)?;
    let root = package
        .rsplit_once('/')
        .map(|x| x.0)
        .unwrap_or("")
        .to_owned();
    let mut out: Vec<Resource> = Vec::new();
    for original in names {
        let n = normalize_path(&original);
        if n == "mimetype" || n == package || n.starts_with("META-INF/") {
            continue;
        }
        let relative = if root.is_empty() {
            n.as_str()
        } else if let Some(r) = n.strip_prefix(&format!("{root}/")) {
            r
        } else {
            continue;
        };
        if [".html", ".xhtml", ".htm", ".opf", ".ncx"]
            .iter()
            .any(|e| relative.to_ascii_lowercase().ends_with(e))
        {
            continue;
        }
        let filename = validated(relative)?;
        let content = read_member(&mut zip, &original)?;
        let resource = Resource {
            media_type: media_type(&filename).into(),
            filename,
            content,
        };
        if let Some(i) = out.iter().position(|r| r.filename == resource.filename) {
            out[i] = resource;
        } else {
            out.push(resource);
        }
    }
    Ok((root, out))
}
const CONTAINER: &str = r#"<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
    <rootfiles>
        <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
    </rootfiles>
</container>"#;
const STYLES: &str = "body { font-family: Georgia, serif; } p { text-indent: 1.5em; margin: 0; }";
fn item(id: &str, path: &str, mime: &str) -> String {
    format!(
        r#"<item id="{}" href="{}" media-type="{}"/>"#,
        attr(id),
        attr(path),
        attr(mime)
    )
}
fn put(z: &mut ZipWriter<File>, name: &str, bytes: &[u8], stored: bool) -> Result<()> {
    let options = SimpleFileOptions::default().compression_method(if stored {
        CompressionMethod::Stored
    } else {
        CompressionMethod::Deflated
    });
    z.start_file(name, options)?;
    z.write_all(bytes)?;
    Ok(())
}
struct Layout {
    chapters: Vec<String>,
    resources: Vec<String>,
    cover_name: Option<String>,
    has_styles: bool,
}

fn validate_layout(book: &Book) -> Result<Layout> {
    let chapters = book
        .chapters
        .iter()
        .map(|c| validated(&c.filename))
        .collect::<Result<Vec<_>>>()?;
    let resources = book
        .resources
        .iter()
        .map(|r| validated(&r.filename))
        .collect::<Result<Vec<_>>>()?;
    let cover_name = book
        .cover
        .as_ref()
        .map(|c| validated(&format!("cover{}", c.extension)))
        .transpose()?;
    if let Some(c) = &book.cover {
        if !c.extension.starts_with('.') || c.extension.contains(['/', '\\']) {
            return Err("invalid cover extension".into());
        }
    }
    let has_styles = resources.iter().any(|r| r == "styles.css");
    let mut names: HashSet<String> = ["content.opf".into(), "toc.ncx".into()]
        .into_iter()
        .collect();
    if !has_styles {
        names.insert("styles.css".into());
    }
    if let Some(name) = &cover_name {
        if !names.insert(name.clone()) {
            return Err("cover collides with EPUB metadata".into());
        }
    }
    for name in resources
        .iter()
        .filter(|r| Some(*r) != cover_name.as_ref())
        .chain(chapters.iter())
    {
        if !names.insert(name.clone()) {
            return Err(format!("duplicate EPUB entry: {name}").into());
        }
    }
    Ok(Layout {
        chapters,
        resources,
        cover_name,
        has_styles,
    })
}

fn build_opf(book: &Book, layout: &Layout) -> String {
    let chapters = &layout.chapters;
    let resources = &layout.resources;
    let cover_name = &layout.cover_name;
    let has_styles = layout.has_styles;
    let mut opf = format!(
        r#"<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="BookID" version="2.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf"><dc:title>{}</dc:title><dc:creator>{}</dc:creator><dc:language>{}</dc:language><dc:identifier id="BookID">urn:uuid:{}</dc:identifier>"#,
        text(&book.title),
        text(&book.author),
        text(&book.language),
        text(&book.uuid)
    );
    if cover_name.is_some() {
        opf.push_str(r#"<meta name="cover" content="cover-image"/>"#);
    }
    opf.push_str("</metadata><manifest>");
    opf.push_str(&item("ncx", "toc.ncx", "application/x-dtbncx+xml"));
    if !has_styles {
        opf.push_str(&item("styles", "styles.css", "text/css"));
    }
    if let (Some(name), Some(c)) = (cover_name, &book.cover) {
        opf.push_str(&item("cover-image", name, &c.media_type));
    }
    let mut resource_index = 1;
    for (r, name) in book.resources.iter().zip(resources) {
        if Some(name) == cover_name.as_ref() {
            continue;
        }
        let id = if name == "styles.css" {
            "styles".to_owned()
        } else {
            let id = format!("resource{resource_index}");
            resource_index += 1;
            id
        };
        opf.push_str(&item(
            &id,
            name,
            if r.media_type.is_empty() {
                media_type(name)
            } else {
                &r.media_type
            },
        ));
    }
    for (i, name) in chapters.iter().enumerate() {
        opf.push_str(&item(
            &format!("chapter{}", i + 1),
            name,
            "application/xhtml+xml",
        ));
    }
    opf.push_str(r#"</manifest><spine toc="ncx">"#);
    for i in 1..=chapters.len() {
        opf.push_str(&format!(r#"<itemref idref="chapter{i}"/>"#));
    }
    opf.push_str("</spine></package>");
    opf
}

fn build_ncx(book: &Book, chapters: &[String]) -> String {
    let mut ncx = format!(
        r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head><meta name="dtb:uid" content="urn:uuid:{}"/><meta name="dtb:depth" content="1"/><meta name="dtb:totalPageCount" content="0"/><meta name="dtb:maxPageNumber" content="0"/></head><docTitle><text>{}</text></docTitle><navMap>"#,
        attr(&book.uuid),
        text(&book.title)
    );
    for (i, (c, name)) in book.chapters.iter().zip(chapters).enumerate() {
        let i = i + 1;
        ncx.push_str(&format!(r#"<navPoint id="navPoint-{i}" playOrder="{i}"><navLabel><text>{}</text></navLabel><content src="{}"/></navPoint>"#,text(&c.title),attr(name)));
    }
    ncx.push_str("</navMap></ncx>");
    ncx
}

fn write_epub(file: File, book: &Book, layout: &Layout, opf: &str, ncx: &str) -> Result<()> {
    let chapters = &layout.chapters;
    let resources = &layout.resources;
    let cover_name = &layout.cover_name;
    let has_styles = layout.has_styles;
    let mut z = ZipWriter::new(file);
    put(&mut z, "mimetype", b"application/epub+zip", true)?;
    put(
        &mut z,
        "META-INF/container.xml",
        CONTAINER.as_bytes(),
        false,
    )?;
    put(&mut z, "OEBPS/content.opf", opf.as_bytes(), false)?;
    put(&mut z, "OEBPS/toc.ncx", ncx.as_bytes(), false)?;
    if !has_styles {
        put(&mut z, "OEBPS/styles.css", STYLES.as_bytes(), false)?;
    }
    for (r, name) in book.resources.iter().zip(resources) {
        if Some(name) != cover_name.as_ref() {
            put(&mut z, &format!("OEBPS/{name}"), &r.content, false)?;
        }
    }
    for (c, name) in book.chapters.iter().zip(chapters) {
        put(
            &mut z,
            &format!("OEBPS/{name}"),
            c.content.as_bytes(),
            false,
        )?;
    }
    if let (Some(name), Some(c)) = (cover_name, &book.cover) {
        put(&mut z, &format!("OEBPS/{name}"), &c.content, false)?;
    }
    z.finish()?.sync_all()?;
    Ok(())
}

pub fn create(path: &Path, book: &Book) -> Result<()> {
    let layout = validate_layout(book)?;
    let opf = build_opf(book, &layout);
    let ncx = build_ncx(book, &layout.chapters);
    atomic_output(path, |file| write_epub(file, book, &layout, &opf, &ncx))
}
